"""Tests for carrying iCloud hearts into Immich, against a fake Immich server."""

import json
import types
from datetime import UTC, datetime
from unittest.mock import patch

import pytest
import requests

from src import accounts, immich_hearts, photo_adopt, photo_download_manager, sync, sync_photos, web_signals
from src.immich_hearts import Listing

FOLDER = "/photos"


class FakeImmich:
    """Answers the three calls; like Immich, an unknown id fails the whole update."""

    def __init__(self):
        self.assets = {}
        self.trash = {}
        self.refuse = set()
        self.puts = []
        self.fail_put = False

    def add(self, path, favorite=False, asset_id=None):
        asset_id = asset_id or f"id-{path}"
        self.assets[f"{FOLDER}/{path}"] = {"id": asset_id, "originalPath": f"{FOLDER}/{path}", "isFavorite": favorite}

    def hearted(self):
        return sorted(p.removeprefix(f"{FOLDER}/") for p, a in self.assets.items() if a["isFavorite"])

    def hide(self, path):
        """Trash the asset, or take its library offline: search no longer returns it."""
        self.trash[f"{FOLDER}/{path}"] = self.assets.pop(f"{FOLDER}/{path}")

    def restore(self, path):
        self.assets[f"{FOLDER}/{path}"] = self.trash.pop(f"{FOLDER}/{path}")

    def get(self, url, headers, timeout):
        asset_id = url.removeprefix("http://immich:2283/api/assets/")
        for asset in [*self.assets.values(), *self.trash.values()]:
            if asset["id"] == asset_id:
                return self._reply(dict(asset))
        return self._reply(error="400", status=400)

    def _reply(self, body=None, error=None, status=200):
        def raise_for_status():
            if error:
                raise requests.HTTPError(error)

        return types.SimpleNamespace(raise_for_status=raise_for_status, json=lambda: body, status_code=status)

    def post(self, url, headers, json, timeout):
        assert url == "http://immich:2283/api/search/metadata"
        assert headers["x-api-key"] == "secret"
        assert json["filter"]["trashedAt"] == {"eq": None}
        items = [dict(self.assets[p]) for p in json["filter"]["originalPath"]["in"] if p in self.assets]
        return self._reply({"assets": {"items": items}})

    def put(self, url, headers, json, timeout):
        assert url == "http://immich:2283/api/assets"
        known = {a["id"]: a for a in [*self.assets.values(), *self.trash.values()]}
        if self.fail_put:
            return self._reply(error="500", status=500)
        if any(i not in known or i in self.refuse for i in json["ids"]):
            return self._reply(error="400", status=400)
        self.puts.append((json["ids"], json["isFavorite"]))
        for i in json["ids"]:
            known[i]["isFavorite"] = json["isFavorite"]
        return self._reply()


@pytest.fixture
def immich(tmp_path, monkeypatch):
    fake = FakeImmich()
    monkeypatch.setattr("src.web_signals._config_dir", lambda: str(tmp_path))
    monkeypatch.setattr(immich_hearts.requests, "post", fake.post)
    monkeypatch.setattr(immich_hearts.requests, "put", fake.put)
    monkeypatch.setattr(immich_hearts.requests, "get", fake.get)
    (tmp_path / "key").write_text("secret\n")
    fake.dir = tmp_path
    Pass.seen = None
    return fake


def config(immich, mode="on", **overrides):
    values = {"hearts": mode, "url": "http://immich:2283/", "folder": FOLDER, "api_key_file": str(immich.dir / "key")}
    return {"photos": {"immich": {**values, **overrides}}}


class Pass:
    """The listing of the last photo pass, which the next hearts step reads."""

    seen = None


def files(*rows, partial=False):
    """A pass that listed these (photo id, path, heart) rows, in this order."""
    Pass.seen = Listing("/photos")
    Pass.seen.photos = [(path, photo, favorite) for photo, path, favorite in rows]
    Pass.seen.partial = partial


def icloud(hearts, **kwargs):
    """A pass that listed one file per photo; ``hearts`` maps a photo id to its heart."""
    files(*((photo, f"{photo}.HEIC", favorite) for photo, favorite in hearts.items()), **kwargs)


def run(conf):
    immich_hearts.sync_hearts(conf, Pass.seen)


def ledger():
    return {k.removesuffix(".HEIC"): v["by"] for k, v in immich_hearts._load_ledger().items()}  # noqa: SLF001


def test_new_hearts_are_set_by_path_and_theirs_are_left(immich):
    for name, favorite in (("A", False), ("B", True), ("C", False)):
        immich.add(f"{name}.HEIC", favorite)
    icloud({"A": True, "B": True, "C": False, "NotScanned": True})
    run(config(immich))
    assert immich.hearted() == ["A.HEIC", "B.HEIC"]
    assert immich.puts == [(["id-A.HEIC"], True)]
    assert ledger() == {"A": "ours", "B": "theirs"}
    immich.add("NotScanned.HEIC")
    run(config(immich))
    assert "NotScanned.HEIC" in immich.hearted()
    assert len(immich.puts) == 2


def test_an_unheart_clears_only_ours(immich):
    immich.add("A.HEIC")
    immich.add("B.HEIC", True)
    icloud({"A": True, "B": True})
    run(config(immich))
    icloud({"A": False, "B": False})
    run(config(immich))
    assert immich.hearted() == ["B.HEIC"]
    assert ledger() == {}


def test_a_heart_cleared_in_immich_stays_cleared_until_hearted_again(immich):
    immich.add("A.HEIC")
    icloud({"A": True})
    run(config(immich))
    immich.add("A.HEIC", False)
    run(config(immich))
    assert immich.hearted() == []
    icloud({"A": False})
    run(config(immich))
    icloud({"A": True})
    run(config(immich))
    assert immich.hearted() == ["A.HEIC"]


def test_dry_run_changes_nothing(immich, caplog):
    immich.add("A.HEIC")
    icloud({"A": True})
    with caplog.at_level("INFO"):
        run(config(immich, "dry_run"))
    assert "would set 1" in caplog.text
    assert (immich.puts, ledger()) == ([], {})
    run(config(immich))
    icloud({"A": False})
    with caplog.at_level("INFO"):
        run(config(immich, "dry_run"))
    assert "would clear 1" in caplog.text
    assert (immich.hearted(), ledger()) == (["A.HEIC"], {"A": "ours"})


def test_a_photo_missing_from_the_pass_is_not_an_unheart(immich):
    immich.add("A.HEIC")
    icloud({"A": True})
    run(config(immich))
    icloud({"Z": False})
    run(config(immich))
    assert immich.hearted() == ["A.HEIC"]


def test_without_a_listing_nothing_happens(immich):
    immich.add("A.HEIC")
    run(config(immich))
    icloud({})
    run(config(immich))
    assert immich.puts == []


def test_a_pass_that_missed_a_library_sets_hearts_but_removes_none(immich):
    immich.add("A.HEIC")
    immich.add("B.HEIC")
    icloud({"A": True})
    run(config(immich))
    icloud({"A": False, "B": True}, partial=True)
    run(config(immich))
    assert immich.hearted() == ["A.HEIC", "B.HEIC"]
    icloud({"A": False, "B": True})
    run(config(immich))
    assert immich.hearted() == ["B.HEIC"]


def test_many_unhearts_at_once_clear_none(immich, caplog):
    names = [f"P{n}" for n in range(immich_hearts.MAX_CLEARS + 1)]
    for name in names:
        immich.add(f"{name}.HEIC")
    icloud(dict.fromkeys(names, True))
    run(config(immich))
    icloud(dict.fromkeys(names, False))
    run(config(immich))
    assert len(immich.hearted()) == len(names)
    assert "clearing none" in caplog.text


def test_a_bad_listing_does_not_forget_what_someone_cleared(immich):
    names = [f"P{n}" for n in range(immich_hearts.MAX_CLEARS + 2)]
    for name in names:
        immich.add(f"{name}.HEIC")
    icloud(dict.fromkeys(names, True))
    run(config(immich))
    immich.add("P0.HEIC", False)
    run(config(immich))
    before = ledger()
    icloud(dict.fromkeys(names, False))
    run(config(immich))
    assert ledger() == before
    icloud(dict.fromkeys(names, True))
    run(config(immich))
    assert "P0.HEIC" not in immich.hearted()


def test_hearts_people_changed_do_not_hold_up_ours(immich, caplog):
    theirs = [f"P{n}" for n in range(immich_hearts.MAX_CLEARS)]
    for name in theirs:
        immich.add(f"{name}.HEIC", True)
    immich.add("A.HEIC")
    immich.add("B.HEIC")
    icloud(dict.fromkeys([*theirs, "A", "B"], True))
    run(config(immich))
    immich.add("B.HEIC", False)
    run(config(immich))
    icloud(dict.fromkeys([*theirs, "A", "B"], False))
    with caplog.at_level("INFO"):
        run(config(immich))
    assert "A.HEIC" not in immich.hearted()
    assert len(immich.hearted()) == len(theirs)
    assert "over the limit" not in caplog.text
    # It may have been a bad list, so the one someone cleared is still known.
    icloud(dict.fromkeys([*theirs, "A", "B"], True))
    run(config(immich))
    assert "B.HEIC" not in immich.hearted()
    assert "A.HEIC" in immich.hearted()


def test_a_copy_missing_from_the_pass_does_not_follow_another_copy(immich):
    immich.add("A.HEIC")
    pair = [_photo(1), _photo(0)]
    pair[1]._asset_record["recordName"] = "asset-B"  # noqa: SLF001 - as iCloudPy stores it
    for photos in (pair, pair[1:]):
        Pass.seen = Listing("/photos")
        for photo, name in zip(reversed(photos), ("A copy.HEIC", "A.HEIC"), strict=False):
            Pass.seen.add(photo, "original", f"/photos/{name}")
        run(config(immich))
    assert immich.hearted() == ["A.HEIC"]


def test_a_failed_write_is_tried_again_and_still_ours(immich):
    immich.add("A.HEIC")
    icloud({"A": True})
    immich.fail_put = True
    with pytest.raises(requests.HTTPError):
        run(config(immich))
    assert ledger() == {"A": "setting"}
    immich.fail_put = False
    # The heart may have landed before the run stopped; it is still ours.
    immich.add("A.HEIC", True)
    run(config(immich))
    assert ledger() == {"A": "ours"}


def test_a_renamed_file_is_hearted_again(immich):
    immich.add("A.HEIC")
    icloud({"A": True})
    run(config(immich))
    files(("A", "new/A.HEIC", True))
    immich.add("new/A.HEIC")
    run(config(immich))
    assert "new/A.HEIC" in immich.hearted()


def test_an_unheart_for_a_photo_immich_lost_does_not_block_the_rest(immich):
    immich.add("A.HEIC")
    immich.add("B.HEIC")
    icloud({"A": True, "B": True})
    run(config(immich))
    del immich.assets[f"{FOLDER}/A.HEIC"]
    icloud({"A": False, "B": False})
    run(config(immich))
    assert (immich.hearted(), ledger()) == ([], {"A": "ours"})


def test_undo_clears_exactly_what_we_set(immich):
    immich.add("A.HEIC")
    immich.add("B.HEIC", True)
    immich.add("Gone.HEIC")
    icloud({"A": True, "B": True, "Gone": True})
    run(config(immich))
    immich.hide("Gone.HEIC")
    with pytest.raises(SystemExit, match="off or dry_run"):
        immich_hearts.undo(config(immich))
    lost = immich.assets.pop(f"{FOLDER}/A.HEIC")
    assert immich_hearts.undo(config(immich, "off")) == (1, 1)
    assert ledger() == {"A": "ours", "B": "theirs"}
    immich.assets[f"{FOLDER}/A.HEIC"] = lost
    assert immich_hearts.undo(config(immich, "dry_run")) == (1, 0)
    immich.restore("Gone.HEIC")
    assert (immich.hearted(), ledger()) == (["B.HEIC"], {"B": "theirs"})
    with pytest.raises(SystemExit):
        immich_hearts.undo({})


def test_the_undo_command_reads_the_config_the_sync_uses(immich, monkeypatch, capsys):
    immich.add("A.HEIC")
    icloud({"A": True})
    run(config(immich))
    path = immich.dir / "elsewhere.yaml"
    path.write_text(json.dumps({"app": {"credentials": {"username": "me@example.com"}}, **config(immich, "off")}))
    monkeypatch.setenv("ENV_CONFIG_FILE_PATH", str(path))
    immich_hearts.main(["undo"])
    assert "Cleared 1 hearts" in capsys.readouterr().out
    assert immich.hearted() == []
    with pytest.raises(SystemExit, match="usage"):
        immich_hearts.main([])


def test_a_key_pasted_as_the_file_name_is_not_logged(immich, caplog):
    icloud({"A": True})
    run(config(immich, api_key_file="pasted-key"))
    assert "no API key" in caplog.text
    assert "pasted-key" not in caplog.text


def test_no_key_only_counts(immich, caplog):
    icloud({"A": True, "B": False})
    run(config(immich, api_key_file=str(immich.dir / "none")))
    assert "iCloud has 1 hearts, 1 not yet carried over" in caplog.text


def test_an_unreadable_ledger_stops_the_run(immich):
    (immich.dir / immich_hearts.LEDGER_FILENAME).write_text("{")
    icloud({"A": True})
    with pytest.raises(json.JSONDecodeError):
        run(config(immich))
    assert immich.puts == []


@pytest.mark.parametrize("mode", [None, False, "off", "yes"])
def test_off_or_unclear_is_off(immich, mode):
    icloud({"A": True})
    assert immich_hearts.settings(config(immich, mode)) is None
    assert immich_hearts.settings({"photos": {"immich": True}}) is None
    assert immich_hearts.settings(config(immich, "on", url="")) is None
    run(config(immich, mode))
    assert immich.puts == []


def test_yaml_on_means_on(immich):
    assert immich_hearts.settings(config(immich, True)).write
    assert not immich_hearts.settings(config(immich, "dry_run")).write


def test_a_failure_never_fails_the_photo_pass(immich, caplog):
    with patch.object(immich_hearts, "sync_hearts", side_effect=requests.ConnectionError("http://secret")):
        sync._perform_immich_hearts({}, None)  # noqa: SLF001
    assert "ConnectionError" in caplog.text
    assert "http://secret" not in caplog.text


def test_a_members_config_has_no_hearts_step(immich):
    member = accounts.Account(id="jo", username="jo@example.com", name="Jo")
    whole = {**config(immich), "accounts": [{"id": "jo", "username": "jo@example.com"}]}
    assert "immich" not in accounts.member_config(whole, member)["photos"]


def _photo(favorite, versions=("original",)):
    return types.SimpleNamespace(
        id="A",
        filename="A.HEIC",
        created=datetime(2026, 12, 1, tzinfo=UTC),
        versions={size: {"filename": "A.HEIC", "size": 1, "type": "public.heic"} for size in versions},
        _master_record={"recordName": "A", "fields": {}},
        _asset_record={"recordName": "asset-A", "fields": {} if favorite is None else {"isFavorite": {"value": favorite}}},
    )


@pytest.mark.parametrize(("raw", "expected"), [(1, True), (0, False), (None, False)])
def test_the_listing_reads_the_heart(raw, expected):
    seen = Listing("/photos")
    seen.add(_photo(raw), "original", "/photos/2026/A.HEIC")
    seen.add(_photo(raw), "live_video_original", "/photos/2026/A.MOV")
    seen.add(_photo(raw), "original", "/photos/2026/A.HEIC.original.bak")
    assert seen.photos == [("2026/A.HEIC", "asset-A", expected)]


@pytest.mark.parametrize("on_disk", [True, False])
def test_the_pass_lists_a_photo_whether_or_not_it_is_on_disk_yet(immich, tmp_path, on_disk):
    photo, dest = _photo(1), str(tmp_path / "photos")
    with (
        immich_hearts.listing(config(immich), dest) as seen,
        patch("src.photo_file_utils.check_photo_exists", return_value=on_disk),
    ):
        task = photo_download_manager.collect_download_task(photo, "original", dest, None, None, None)
    assert (task is None) is on_disk
    [(path, asset_id, hearted)] = seen.photos
    assert (asset_id, hearted) == ("asset-A", True)
    assert path.endswith(".HEIC")
    assert "/" not in path


def test_a_file_adopted_from_another_tool_is_listed(immich, tmp_path):
    dest = str(tmp_path / "photos")
    adopter = types.SimpleNamespace(find=lambda *_, **__: f"{dest}/old/A.HEIC", adopted=0, source="other")
    token = photo_adopt.ADOPTER.set(adopter)
    try:
        with (
            immich_hearts.listing(config(immich), dest) as seen,
            patch("src.photo_file_utils.check_photo_exists", return_value=False),
        ):
            photo_download_manager.collect_download_task(_photo(1), "original", dest, None, None, None)
    finally:
        photo_adopt.ADOPTER.reset(token)
    assert seen.photos == [("old/A.HEIC", "asset-A", True)]


def test_nothing_is_collected_while_hearts_are_off(immich):
    with immich_hearts.listing({"photos": {}}, "/photos") as seen:
        assert seen is None
    with immich_hearts.listing(config(immich), "/photos") as seen:
        assert immich_hearts.LISTING.get() is seen
    assert immich_hearts.LISTING.get() is None


@pytest.mark.parametrize("state", ["FINISHED", "RUNNING"])
def test_a_library_still_being_indexed_makes_the_listing_partial(immich, tmp_path, state):
    library = types.SimpleNamespace(indexing_state=state, all=[])
    photos = types.SimpleNamespace(libraries={"PrimarySync": library})
    conf = config(immich)
    conf["photos"]["destination"] = str(tmp_path / "photos")
    with (
        immich_hearts.listing(conf, "/photos") as seen,
        patch.object(sync_photos, "_sync_albums_by_configuration", return_value=(0, 0)),
    ):
        sync_photos.sync_photos(conf, photos)
    assert seen.partial is (state != "FINISHED")


def test_the_hearts_step_runs_with_what_the_pass_saw(immich, tmp_path):
    immich.add("A.HEIC")
    conf = config(immich)
    conf["photos"]["destination"] = str(tmp_path / "photos")

    def fake_pass(config, photos):  # noqa: ARG001 - called by keyword
        immich_hearts.LISTING.get().add(_photo(1), "original", str(tmp_path / "photos" / "A.HEIC"))
        return 0, 0

    state = types.SimpleNamespace(enable_sync_photos=True, photos_time_remaining=0)
    with (
        patch.object(sync.sync_photos, "sync_photos", fake_pass),
        patch.object(sync.config_parser, "prepare_photos_destination", return_value=str(tmp_path / "photos")),
    ):
        sync._perform_photos_sync(conf, types.SimpleNamespace(photos=None), state, 60)  # noqa: SLF001
    assert immich.hearted() == ["A.HEIC"]


def test_an_unheart_reaches_a_trashed_photo(immich):
    immich.add("A.HEIC")
    icloud({"A": True})
    run(config(immich))
    immich.hide("A.HEIC")
    icloud({"A": False})
    run(config(immich))
    immich.restore("A.HEIC")
    run(config(immich))
    assert (immich.hearted(), ledger()) == ([], {})


def test_two_icloud_records_of_one_file_are_one_heart(immich):
    immich.add("A.HEIC")
    files(("1", "A.HEIC", True), ("2", "A.HEIC", True))
    run(config(immich))
    files(("1", "A.HEIC", False), ("2", "A.HEIC", True))
    run(config(immich))
    assert immich.hearted() == ["A.HEIC"]
    files(("1", "A.HEIC", False), ("2", "A.HEIC", False))
    run(config(immich))
    assert immich.hearted() == []


def test_a_second_record_does_not_put_back_a_heart_someone_cleared(immich):
    immich.add("A.HEIC")
    files(("1", "A.HEIC", True))
    run(config(immich))
    immich.add("A.HEIC", False)
    files(("1", "A.HEIC", True), ("2", "A.HEIC", True))
    run(config(immich))
    assert immich.hearted() == []


@pytest.mark.parametrize("trashed", [True, False])
def test_a_rename_does_not_put_back_a_heart_someone_cleared(immich, trashed):
    immich.add("A.HEIC")
    files(("A", "A.HEIC", True))
    run(config(immich))
    immich.add("A.HEIC", False)
    if trashed:
        immich.hide("A.HEIC")
    immich.add("A.JPG")
    files(("A", "A.JPG", True))
    for _ in range(2):
        run(config(immich))
    assert immich.hearted() == []


def test_an_edit_and_its_revert_leave_no_heart_behind(immich):
    immich.add("A.HEIC")
    files(("A", "A.HEIC", True))
    run(config(immich))
    immich.hide("A.HEIC")
    immich.add("A.JPG")
    files(("A", "A.JPG", True))
    run(config(immich))
    assert immich.hearted() == ["A.JPG"]
    immich.hide("A.JPG")
    immich.restore("A.HEIC")
    files(("A", "A.HEIC", True))
    run(config(immich))
    assert ledger() == {"A": "ours", "A.JPG": "ours"}
    files(("A", "A.HEIC", False))
    run(config(immich))
    immich.restore("A.JPG")
    run(config(immich))
    assert (immich.hearted(), ledger()) == ([], {})


def test_a_heart_cleared_then_added_by_hand_is_theirs(immich):
    immich.add("A.HEIC")
    immich.add("B.HEIC")
    icloud({"A": True, "B": True})
    run(config(immich))
    immich.add("A.HEIC", False)
    immich.add("B.HEIC", False)
    run(config(immich))
    assert ledger() == {"A": "cleared", "B": "cleared"}
    immich.add("A.HEIC", True)
    run(config(immich))
    assert ledger() == {"A": "theirs", "B": "cleared"}
    immich.add("B.HEIC", True)
    icloud({"A": False, "B": False})
    run(config(immich))
    assert (immich.hearted(), ledger()) == (["A.HEIC", "B.HEIC"], {})


def test_a_new_asset_at_the_same_path_is_hearted_again(immich):
    immich.add("A.HEIC", asset_id="old")
    icloud({"A": True})
    run(config(immich))
    immich.add("A.HEIC", asset_id="new")
    run(config(immich))
    assert immich.hearted() == ["A.HEIC"]
    # Un-hearted after another re-scan: the new asset's heart is not ours to clear.
    immich.add("A.HEIC", True, asset_id="newer")
    icloud({"A": False})
    run(config(immich))
    assert immich.hearted() == ["A.HEIC"]


def test_one_refused_asset_does_not_hold_up_the_rest(immich, caplog):
    names = [f"P{n}" for n in range(immich_hearts._FIND_BATCH + 1)]  # noqa: SLF001
    for name in names:
        immich.add(f"{name}.HEIC")
    immich.refuse = {"id-P0.HEIC"}
    icloud(dict.fromkeys(names, True))
    with caplog.at_level("INFO"):
        run(config(immich))
    assert len(immich.hearted()) == len(names) - 1
    assert "P0" not in ledger()
    assert "1 refused" in caplog.text
    immich.refuse = {"id-P1.HEIC"}
    icloud({"P1": False, "P2": False})
    run(config(immich))
    assert ledger()["P1"] == "ours"
    assert "P2" not in ledger()


def test_a_raised_limit_lets_many_unhearts_through(immich):
    names = [f"P{n}" for n in range(immich_hearts.MAX_CLEARS + 1)]
    for name in names:
        immich.add(f"{name}.HEIC")
    icloud(dict.fromkeys(names, True))
    run(config(immich))
    icloud(dict.fromkeys(names, False))
    run(config(immich, max_clears=len(names)))
    assert (immich.hearted(), ledger()) == ([], {})


@pytest.mark.parametrize("bad", [{"max_clears": "9"}, {"max_clears": True}])
def test_an_unclear_option_is_off(immich, bad):
    assert immich_hearts.settings(config(immich, **bad)) is None


@pytest.mark.parametrize("purged", [True, False])
def test_a_heart_cleared_before_a_rename_comes_back_when_hearted_again(immich, purged):
    immich.add("A.HEIC")
    files(("A", "A.HEIC", True))
    run(config(immich))
    immich.add("A.HEIC", False)
    run(config(immich))
    immich.hide("A.HEIC")
    if purged:
        immich.trash.clear()
    immich.add("A.JPG")
    files(("A", "A.JPG", True))
    run(config(immich))
    assert immich.hearted() == []
    files(("A", "A.JPG", False))
    run(config(immich))
    files(("A", "A.JPG", True))
    run(config(immich))
    assert immich.hearted() == ["A.JPG"]


def test_a_heart_that_was_theirs_and_cleared_stays_cleared_after_a_rename(immich):
    immich.add("A.HEIC", True)
    files(("A", "A.HEIC", True))
    run(config(immich))
    immich.add("A.HEIC", False)
    immich.hide("A.HEIC")
    immich.add("A.JPG")
    files(("A", "A.JPG", True))
    run(config(immich))
    assert immich.hearted() == []


def test_another_photo_with_a_reused_name_gets_its_heart(immich):
    immich.add("A.HEIC")
    files(("old", "A.HEIC", True))
    run(config(immich))
    immich.add("A.HEIC", False)
    run(config(immich))
    files(("new", "A.HEIC", True))
    run(config(immich))
    assert immich.hearted() == ["A.HEIC"]


def test_undo_remembers_what_people_cleared(immich):
    for name in "ABC":
        immich.add(f"{name}.HEIC")
    icloud(dict.fromkeys("ABC", True))
    run(config(immich))
    immich.add("A.HEIC", False)
    run(config(immich))
    immich.add("B.HEIC", False)
    assert immich_hearts.undo(config(immich, "off")) == (1, 0)
    run(config(immich))
    assert immich.hearted() == ["C.HEIC"]


def test_a_refused_copy_does_not_replace_our_heart(immich):
    immich.add("A.HEIC", asset_id="mine")
    icloud({"A": True})
    run(config(immich))
    immich.hide("A.HEIC")
    immich.add("A.HEIC", asset_id="partners")
    immich.refuse = {"partners"}
    run(config(immich))
    icloud({"A": False})
    run(config(immich))
    immich.restore("A.HEIC")
    assert (immich.hearted(), ledger()) == ([], {})


def test_a_lost_answer_to_an_unheart_is_not_someones_clear(immich, monkeypatch):
    immich.add("A.HEIC")
    icloud({"A": True})
    run(config(immich))
    icloud({"A": False})

    def lost(*args, **kwargs):
        immich.put(*args, **kwargs)
        raise requests.Timeout

    with monkeypatch.context() as patched, pytest.raises(requests.Timeout):
        patched.setattr(immich_hearts.requests, "put", lost)
        run(config(immich))
    assert immich.hearted() == []
    icloud({"A": True})
    run(config(immich))
    assert (immich.hearted(), ledger()) == (["A.HEIC"], {"A": "ours"})


def test_the_status_is_logged(immich, caplog):
    error = requests.HTTPError("http://secret", response=types.SimpleNamespace(status_code=403))
    with patch.object(immich_hearts, "sync_hearts", side_effect=error):
        sync._perform_immich_hearts({}, None)  # noqa: SLF001
    assert "status 403" in caplog.text
    assert web_signals.get_sync_state("photos")["immich_hearts"]["problem"] == "key_refused"
    assert "http://secret" not in caplog.text


def card():
    """What the Photos card is told, without its timestamp."""
    record = dict(web_signals.get_sync_state("photos")["immich_hearts"])
    assert record.pop("completed_at") > 0
    return record


def test_a_photo_in_two_libraries_is_hearted_by_either(immich):
    immich.add("mine/A.HEIC")
    immich.add("ours/A.HEIC")
    files(("A", "mine/A.HEIC", True), ("A", "ours/A.HEIC", False))
    run(config(immich))
    assert immich.hearted() == ["mine/A.HEIC"]
    files(("A", "ours/A.HEIC", True))
    run(config(immich))
    assert immich.hearted() == ["mine/A.HEIC", "ours/A.HEIC"]


def test_every_copy_of_a_photo_is_hearted(immich):
    immich.add("all/A.HEIC")
    immich.add("Beach/A.HEIC")
    files(("A", "all/A.HEIC", True), ("A", "Beach/A.HEIC", True))
    run(config(immich))
    assert immich.hearted() == ["Beach/A.HEIC", "all/A.HEIC"]
    files(("A", "all/A.HEIC", False), ("A", "Beach/A.HEIC", False))
    run(config(immich))
    assert (immich.hearted(), ledger()) == ([], {})


def test_the_card_is_told_the_counts(immich):
    for name, favorite in (("A", False), ("B", True)):
        immich.add(f"{name}.HEIC", favorite)
    icloud({"A": True, "B": True, "NotScanned": True})
    run(config(immich, "dry_run"))
    assert card() == {"dry_run": True, "new": 1, "total": 2, "missing": 1, "held": 0}
    run(config(immich))
    assert card() == {"dry_run": False, "new": 1, "total": 2, "missing": 1, "held": 0}
    run(config(immich))
    assert card() == {"dry_run": False, "new": 0, "total": 2, "missing": 1, "held": 0}
    icloud({"A": False, "B": True})
    run(config(immich, max_clears=0))
    assert card() == {"dry_run": False, "new": 0, "total": 1, "missing": 0, "held": 1}


def test_the_card_is_told_what_is_missing(immich):
    run(config(immich))
    assert card() == {"problem": "waiting"}
    icloud({"A": True})
    run(config(immich, api_key_file="/nope"))
    assert card() == {"problem": "no_key"}


@pytest.mark.parametrize(
    ("error", "problem"),
    [
        (requests.HTTPError(response=types.SimpleNamespace(status_code=401)), "key_refused"),
        (requests.HTTPError(response=types.SimpleNamespace(status_code=500)), "failed"),
        (requests.ConnectionError(), "unreachable"),
        (requests.Timeout(), "unreachable"),
        (KeyError("x"), "failed"),
    ],
)
def test_a_failure_is_named(error, problem):
    assert immich_hearts.problem_of(error) == problem


def test_a_card_that_cannot_be_written_never_fails_the_pass(immich):
    with (
        patch.object(immich_hearts, "sync_hearts", side_effect=KeyError("x")),
        patch.object(web_signals, "record_immich_hearts", side_effect=OSError),
    ):
        sync._perform_immich_hearts({}, None)  # noqa: SLF001
