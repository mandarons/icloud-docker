# Photos Sync

The photos sync system (`src/sync_photos.py` + 6 helper modules) handles downloading photos from iCloud Photos to local storage.

## Responsibilities

- Enumerate photos from iCloud libraries (own + shared)
- Support album-based organization with `all_albums` mode
- Deduplicate across albums using hardlinks
- Filter by file extensions and album preferences
- Support multiple file sizes (original, full/adjusted, medium, thumb, live_video, original_alt)
- Handle date-based folder organization via `folder_format`, scoped to album
  folders by `folder_format_in_albums`
- Name files via `photos.filename_format` (metadata/simple) or a single
  `photos.file_format` template; optionally preserve originals of edited
  photos as `*.original.bak` (`photos.preserve_originals_as_bak`)
- Clean up obsolete local photos when enabled
- Bound download streams with `photos.request_timeout` (default 30s)

## Module Map

| Module | Responsibility |
|--------|---------------|
| `sync_photos.py` | Entry point — `sync_photos()` orchestrates the process |
| `album_sync_orchestrator.py` | Album synchronization coordination |
| `photo_download_manager.py` | Parallel download task collection and execution |
| `photo_filter_utils.py` | Photo filtering by extensions and album preferences |
| `photo_path_utils.py` | Path normalization, folder format handling |
| `photo_file_utils.py` | File operations, metadata, 410 Gone retry |
| `download_report.py` | Per-run record of photo transfers that could not be verified |
| `served_size_ledger.py` | Persistent accepted-size exceptions for edited renditions |
| `photo_cleanup_utils.py` | Obsolete file removal |
| `immich_hearts.py` | Sets an Immich favorite on every hearted photo after the pass, found by exact path. `listing()` collects each photo's file and heart while the pass runs; the ledger `/config/immich-hearts.json` says who set each heart (`ours`, `theirs`, `cleared`, or `setting` while a write is under way), so only hearts this app set are ever cleared |
| `hardlink_registry.py` | `HardlinkRegistry` class for deduplication |

## Boundaries

Photos sync is purely a download system. It writes to the local filesystem at the path configured in `photos.destination`.

## Key Entry Points

| Function | Purpose |
|----------|---------|
| `sync_photos(config, photos)` | Main entry — enumerate libraries, delegate to album sync |
| `sync_album_photos(...)` | Sync a single album's photos |
| `create_hardlink_registry(...)` | Create registry for cross-album dedup |
| `remove_obsolete_files(destination, tracked, ...)` | Delete local files absent from the run's tracked set; refuses above `obsolete_delete_limit_percent`; `exclude_dirs` are never entered (`sync_photos` always passes `<photos destination>/Shared Albums`, in every library layout) |
| `log_download_summary()` | Log the run's count of transfers that could not be verified |
| `photo_index.Recorder(index, root)`, `recording(recorder)`, `Recorder.record(...)` / `note_failure()` / `finish(libraries, not_finished)` | With `photos.shared_albums` on, `sync_photos` makes a recorder current for the duration of the pass (cleared even on error). Existing files are indexed when found, new files only after their download verifies; only `original` and a Live Photo's own video (variant `live_video`, when `live_video_original` is a requested size) are indexed, each with the library asset's id. With the setting off there is no recorder and nothing is recorded |
| `build_manifest(album, items, subscribed_by)`, `write_if_changed(path, manifest)`, `mark_removed(old_items, current_ids, today)`, `read_items(path)`, `read_manifest(path)` | `Shared Albums/<Album>.json`: every photo in album order with where its file is, plus the album's `created`, `added` and `removed` dates. Written atomically (fsynced) and only when the bytes change; a vanished photo or album is marked `removed` and its files stay. `read_items` gives `None` for a missing manifest, moves an unparseable one aside as `.corrupt` with a warning, and skips single unreadable items
| `SharedAlbumsState.load(path, manifests_root)` / `.save()`, `recover_albums(root)`, `assign_folder(state, album)`, `rename_on_disk(root, old, new)` | `/config/shared-albums.json`: the change cursor and every album ever seen, saved with fsync. A lost or unreadable state is set aside as `.corrupt` and, given the `Shared Albums` folder, each album is rebuilt from its manifest (dates, name, owner, folder) so `added` and `created` are not re-stamped. Folder names are unique and filesystem-safe (owner first name, then `(2)`, on a clash), and never equal to another album's manifest name (`Foo.json` vs `Foo`). Renames move the folder and its manifest together, only if the manifest is a plain file, and refuse when the target exists. `failures` holds the consecutive-failure count and reason per asset id. `rename_on_disk` treats "old gone, new present" as already done, which is what a crash between the move and the save leaves |
| `list_changes(service, state, exclude) -> Listing` | Reads the album list from a full `changes(None)` call (the saved cursor is used only for a second call that says which albums Apple names as changed), and says which albums are `pending`: new, came back, a moved or unreadable tag, or named as changed. Nothing is listed here: `Listing.assets(album)` lists one album, and the step calls it right before downloading that album, because the download links Apple signs while listing expire. A listing that fails part-way marks that album `failed` and changes nothing about it (its tag is not saved, so the next cycle tries again); an album the state knows but Apple no longer lists is `gone` (only a full list can say so); excluded names are skipped and never gone; an album whose name Apple did not give is left out of the cycle altogether. `changes`/`views` errors raise before anything is listed |
| `Planner(index, existing, root).plan_album(guid, folder, assets, names) -> Plan`, `known_from_items(items)`, `photo_keys(...)` | One local file per photo; one `Planner` serves the whole cycle, so the first album to hold a photo gets the file and later albums point at it. An asset whose fields cannot be read gets an item with no file and is counted in `Plan.broken` (its album is tried again next cycle); the rest of the album goes on. Per photo, first match wins: a file another album already holds (same fingerprint, or same capture second and size), then a library original from the photo index (tier 1 fingerprint, behind `MATCH_BY_FINGERPRINT`; tier 2 capture second + name + kind; only `original` index entries, and only if the file is really there and not empty), then download into `Shared Albums/<Album>/`. The household contributor never decides. Same second and name with another size is downloaded and marked `possible duplicate`; unsure library pairs go to `Plan.unsure` and download meanwhile. Name clashes take ` (2)`; a Live Photo's video takes the still's name with its own extension, and a Live Photo whose still matches a library file keeps the library's own video if it has one, else the album's video is downloaded beside the album folder's files; an untracked file of exactly the declared size is adopted, never overwritten. With no index, everything downloads |
| `download(plan, root, max_threads, timeout) -> DownloadResult` | Fetches a plan through the photo pass's own download-and-verify (`.part` file, size check, then rename), stamping the capture time (else the date added). A failure is a failed file, never an exception; nothing is deleted |
| `sync_shared_albums(config, api, photos_root) -> SharedAlbumsResult(albums, new, failed) \| None` | The step `sync.py` runs after the photo pass, only with `photos.shared_albums` on and `api.shared_albums` present (an older iCloudPy is logged once and skipped). `api.shared_albums` raising `ICloudPyServiceNotActivatedException` is logged once and skipped too. Order: load state (recovering dates from manifests if lost) and the photo index, `list_changes`, register new/renamed albums (a rename moves the folder and manifest and repoints every manifest into it), then for each pending album in turn: list it, plan it, download it, write its manifest, save state (an album that came back loses its `removed` date only once it has been listed); then mark gone albums `removed`, settle unsure pairs, reconcile, save state. A tag is saved only for an album that arrived whole, and the cursor only after a cycle with no failure, so a failure is retried; a failed file is `null` in the manifest. Its only removal is reconcile replacing an album copy with the library original, and an error never fails the photo pass (`sync._perform_shared_albums` logs the error type only). Each cycle first clears the tag of any album whose manifest points at a file that is missing or empty (a photo deleted from a library, an album copy removed), so it is listed again, matched against the library again or downloaded; removed and unavailable items are not checked. The same goes for an album whose manifest is missing or unreadable, so the manifest is rewritten. An unreadable manifest or state file is moved to `<name>.corrupt` (`.corrupt.1`, `.corrupt.2`, ... when taken), never over an earlier one. An expired download link (`gone_410`) never counts: the album's tag is cleared so it is listed again for fresh links. A file that fails to download three cycles in a row is marked `unavailable` with the reason in its manifest item (still listed, no file) and stops holding back the album's tag and the cursor; a later success clears it. A Live Photo keeps its `live_video` when its album is re-listed or another album points at it; a known still whose video is gone gets just the video fetched again. The state is saved as soon as a folder rename has moved the files |
| `reconcile(state, items_by_guid, index, root, recycle_bin, safe, just_written) -> (ReconcileResult, items)` | The only deletes in Shared Albums, run last in the step. When a library `original` now holds an album photo, the album copy is removed (into the Photos recycle bin when configured) and every manifest item that pointed at it is repointed to the library file with its match tier. Every guard must hold: the file is in `state.written` (downloaded by this feature, never merely adopted) and was not downloaded this cycle, is still the downloaded size, and lies inside `Shared Albums`; every item pointing at it matches (fingerprint when `MATCH_BY_FINGERPRINT`, capture second + name + kind, or a cached visual check that said yes, and only for a library copy with the same name and a capture time off by whole hours) a library `original` whose file exists, is a regular file is not empty and is not the album copy itself (compared by real path, case-folded) right now; and `safe` holds (the index is complete for every backed-up library, so none failed, was still indexing, had a failed download, or was narrowed by filters). A same-second look-alike with another name (a burst) never decides: the album copy stays and its manifest item says `possible duplicate`. A Live Photo's video goes only when the library photo has a video of its own, else it stays and `live_video` keeps pointing at it. Restoring is the other direction and lives in `step._force_lost_files`: a library copy that disappears makes the album list again and download its copy |
| `looks_same.dhash(bytes)`, `distance(a, b)`, `looks_same(a, b)`, `check_pairs(unsure, state, api, service, timeout, limit=200)` | The visual check for unsure pairs (same capture second with another name, or same name with the time off by whole hours). A 9x8 greyscale difference hash; at most 4 of 64 bits apart is the same picture, and a flat picture never matches. Thumbnails come from the album asset's `thumbnail_url` over the shared streams session and, for the library side, a `records/lookup` of the asset id the photo index keeps (icloudpy has no lookup by id). Verdicts are cached in `state.pairs` as `"<album asset id>|<library asset id>"` and each pair is checked once; a pair that cannot be fetched or read is not stored and is tried again; at most 200 new pairs per cycle. Pairs are found when an album is listed. Pillow is optional: without it nothing is compared and unsure pairs count as different. Logs counts only |

## File Size Variants

| Variant | Description |
|---------|-------------|
| `original` | Full-resolution image, as uploaded |
| `full` (alias `adjusted`) | Apple's rendered **edit** (crop, filters, portrait, markup), `resJPEGFull*` on the `CPLAsset` record (`resVidFull*` for an edited video). Edited assets only; usually HEIC and JPEG for older edits, whatever the original was, and QuickTime/MPEG-4 for a video — the extension comes from the version's MIME type. A `full` that only the `CPLMaster` record carries is Apple's display render for a format it does not show natively (PNG, RAW, GIF, some MP4), not an edit, and is ignored |
| `original_alt` (alias `alternative`) | RAW/JPEG pair alternate (`resOriginalAltRes`) — **not** an edit |
| `medium` | Medium-quality; on an edited asset it describes the edit |
| `thumb` | Thumbnail; on an edited asset it describes the edit |
| `live_video_original` | Live Photo video (full-res) |
| `live_video_medium` | Live Photo video (medium) |
| `live_video_thumb` | Live Photo video (thumb) |

## Invariants

- All file paths MUST be NFC-normalized with `unicodedata.normalize("NFC", path)`
- `use_hardlinks` mode requires `all_albums: true`
- `photo-index.json` is built only when `photos.shared_albums` is on, from data the pass already holds (no file reads). A library counts as complete (`PhotoIndex.complete_for()`) only if it did not fail, was not still indexing, and no download in the pass failed (one failure means the index vouches for no library). The step, not the index, also refuses to remove anything when `filters.albums`, `filters.extensions` or a `file_sizes` list without `original` hide some photos. Entries carry a `variant`; helpers take `variant="original"` to skip a Live Photo's video
- `<photos destination>/Shared Albums` is never entered by obsolete-file cleanup, in any library layout (including a library mapped to the photos folder itself); the exclusion is passed on every `remove_obsolete_files` call and is in place whether or not `shared_albums` is on
- `HardlinkRegistry` tracks hardlinks across albums to prevent duplicates. It is seeded from files already on disk (first writer wins, so `All Photos` stays the reference) as well as from transfers this run makes, so a backup produced by an earlier sync is still a valid link source
- `folder_format` uses strftime patterns (e.g., `"%Y/%m"`)
- `folder_format_in_albums: false` writes user album folders flat; `All Photos`
  and the `all` folder always honour `folder_format`, and subalbums inherit
  their album's choice. The key only scopes the format — it is not a second
  format string
- `enumeration_chunk_size` bounds peak download-task memory (default 1000 photos/chunk); an album-pass set of `(master, asset)` IDs prevents a duplicate paged entry from queuing the same asset again, including after a chunk drains. Distinct edits that share a master remain separate. The ID set grows with queued assets, not with downloaded task objects. The download buffer also drains once its oldest task is `BUFFERED_DOWNLOAD_MAX_AGE_SEC` old (10 minutes, checked between photos, so best effort; the URL refresh covers what still expires), because download URLs expire ~30-40 minutes after the listing that returned them and, on a mostly backed-up library, pending downloads trickle in across the whole walk
- HTTP 410 Gone triggers download URL refresh via `_refresh_photo_download_url()`, which looks the records up (with the download's request timeout on the lookup POST) in their own `zoneID` (from the master record), falling back to the service's zone. It looks up **both** the `CPLMaster` record and — when the asset record carries a rendition — the `CPLAsset` record: the edit's URL (`resJPEGFull*`) lives on the asset record, whose `recordName` differs from the master's. Refreshing only the master leaves an edited photo looping on 410. icloudpy gives every asset the photos service, whose zone is the primary library, so a Shared Library asset looked up there is never found
- `photos.filters.fallback_to_original` substitutes `original` when an asset has no copy of a requested size; `live_video_*` requests never fall back, because the still image's bytes under a `.mov` name are not a video
- Downloads stream to a `.part` file and are verified before being moved into
  place — a partial or wrong-body transfer never occupies the photo's path and
  never destroys the previous good copy. A mismatch against the CloudKit-declared
  version size is kept only when the response is a success, is not
  content-encoded, and its own `Content-Length` equals the bytes written: iCloud's
  declared size can be stale for an edited `full` rendition, and a complete served
  body is what the URL actually offers. Every other failure — a short or
  Content-Length-mismatched body, an error status, or an encoded body — discards
  the partial and is recorded once per asset with its id, reason, and
  declared/received byte counts. One run summary reports how many photos could
  not be verified. The accepted served size is persisted per rendition in
  `.served-photo-sizes.json` under the config directory; `check_photo_exists`
  consults it, so the next sync skips the file instead of downloading it again.
  A changed declared size or a different local length invalidates the
  exception. A path enters the tracked-file set only after its write (or
  hardlink) succeeds, so obsolete cleanup cannot preserve a file that was never
  written
- Photo renames (Live Photo self-heal, legacy migration) log what moved; a
  rename that replaces an existing file logs a warning, and no rename may
  start from the path the still legitimately occupies
- Failed libraries are isolated (one unreadable library does not stop the
  others) and are excluded from obsolete cleanup, which would otherwise read
  their files as "server dropped these"
- A library Apple is still indexing is opened anyway (`photos_require_finished_index=False`) and synced: Apple can report a library as indexing for weeks while listing it in full. Until its `indexing_state` reads `FINISHED` its listing may be incomplete, so it is kept out of obsolete-file cleanup exactly like a library that failed, and with a single shared destination nothing is cleaned while any library indexes. A warning names each such library every cycle
- URL refresh MUST use CloudKit `records/lookup`, not `records/query` — `CPLMaster`
  is not a query-indexable type and querying it always fails with
  `Type is not marked indexable: CPLMaster (BAD_REQUEST)`
- Repeated consecutive refresh failures escalate from DEBUG to WARNING, so a
  systematically broken refresh path is visible without debug logging
- Obsolete-file cleanup refuses to delete more than
  `obsolete_delete_limit_percent` of a destination in one run (default 25,
  0 disables). Cleanup infers deletions from absence in the run's
  tracked-file set, so a bug that leaves paths untracked reads as "the
  server dropped these"; above the limit the run reports and deletes nothing
- With `app.recycle_bin.enabled`, cleanup moves what it would delete to
  `<root>/Recently Deleted/photos/<date>/` (`src/recycle_bin.py`), under the
  library's folder when `library_destinations` is set (its name when the
  mapping points outside the destination), so two libraries' identical
  paths never collide. The bin decides only how, never what: the limit and the failed-library exclusions
  apply unchanged, and files already in the bin are neither cleaned up nor
  counted toward the limit

## Dependencies

- **Depends on:** `config_parser`, `filesystem_utils`, `icloudpy.services.photos`
- **Depended on by:** `sync.py`

## Tests

- `tests/test_sync_photos.py` — photos sync tests
- `tests/test_photo_cleanup_utils.py` — cleanup tests
- `tests/test_live_photo_extension.py` — live photo handling
- `tests/test_live_photo_pair_download.py` — live photo pairing
- Run: `ENV_CONFIG_FILE_PATH=./tests/data/test_config.yaml pytest tests/test_sync_photos.py`

## Related Docs

- [Sync Cycle Flow](../flows/sync-cycle.md)
- [Coding Standards](../standards/coding.md)
