"""Tests for Shared Album manifests."""

import json
import os
from unittest.mock import patch

import pytest

from src.shared_albums.manifest import (
    MATCH_FINGERPRINT,
    MATCH_POSSIBLE_DUPLICATE,
    MATCH_TIME_AND_NAME,
    ManifestItem,
    build_manifest,
    mark_removed,
    read_items,
    read_manifest,
    repoint_manifest,
    write_if_changed,
)
from tests.shared_albums_fakes import album_state


def _album(removed=None):
    return album_state(owner="Sam", created="2024-06-30T19:04:00Z", removed=removed)


def _items():
    return [
        ManifestItem(
            id="S1",
            file="Shared Albums/Beach Week/IMG_8812.JPG",
            added_by="Sam",
            added="2025-07-05T18:02:11Z",
            taken="2025-07-04T13:22:10Z",
            kind="photo",
            live_video="Shared Albums/Beach Week/IMG_8812.MOV",
        ),
        ManifestItem(
            id="S2",
            file="Alex/2025/07/04/IMG_1234.HEIC",
            added_by="Alex",
            kind="photo",
            in_library=True,
            match=MATCH_TIME_AND_NAME,
        ),
        ManifestItem(id="S3", file=None, added_by="Alex", in_library=True, match=MATCH_FINGERPRINT),
        ManifestItem(id="S4", file="Shared Albums/Beach Week/IMG_9001.JPG", removed="2026-12-01"),
    ]


class TestBuildManifest:
    def test_manifest_shape_matches_spec(self):
        manifest = build_manifest(_album(), _items(), ["main", "alex"])
        assert {k: manifest[k] for k in manifest if k != "items"} == {
            "album": "Beach Week",
            "id": "A1",
            "owner": "Sam",
            "subscribed_by": ["main", "alex"],
            "created": "2024-06-30T19:04:00Z",
            "added": "2026-12-01",
            "removed": None,
        }
        first, library, missing, removed = manifest["items"]
        assert first == {
            "id": "S1",
            "file": "Shared Albums/Beach Week/IMG_8812.JPG",
            "added_by": "Sam",
            "added": "2025-07-05T18:02:11Z",
            "taken": "2025-07-04T13:22:10Z",
            "kind": "photo",
            "live_video": "Shared Albums/Beach Week/IMG_8812.MOV",
        }
        assert library == {
            "id": "S2",
            "file": "Alex/2025/07/04/IMG_1234.HEIC",
            "added_by": "Alex",
            "kind": "photo",
            "in_library": True,
            "match": "time and name",
        }
        assert missing["file"] is None
        assert missing["match"] == "fingerprint"
        assert removed == {"id": "S4", "file": "Shared Albums/Beach Week/IMG_9001.JPG", "removed": "2026-12-01"}
        assert [i["id"] for i in manifest["items"]] == ["S1", "S2", "S3", "S4"]

    def test_album_gone_sets_album_removed(self):
        manifest = build_manifest(_album(removed="2026-12-09"), [], [])
        assert manifest["removed"] == "2026-12-09"
        assert manifest["created"] == "2024-06-30T19:04:00Z"
        assert manifest["added"] == "2026-12-01"
        assert manifest["items"] == []

    def test_match_vocabulary(self):
        assert MATCH_POSSIBLE_DUPLICATE == "possible duplicate"


class TestWriteIfChanged:
    def test_writes_stable_sorted_output(self, tmp_path):
        path = str(tmp_path / "Shared Albums" / "Beach Week.json")
        manifest = build_manifest(_album(), _items(), ["main"])
        assert write_if_changed(path, manifest) is True
        text = open(path, encoding="utf-8").read()
        assert text.endswith("\n")
        assert json.loads(text) == manifest
        assert text.index('"added"') < text.index('"album"') < text.index('"items"')
        assert os.listdir(os.path.dirname(path)) == ["Beach Week.json"]

    def test_unchanged_manifest_not_rewritten(self, tmp_path):
        path = str(tmp_path / "Beach Week.json")
        manifest = build_manifest(_album(), _items(), ["main"])
        write_if_changed(path, manifest)
        os.utime(path, (1_000_000, 1_000_000))
        assert write_if_changed(path, manifest) is False
        assert os.stat(path).st_mtime == 1_000_000

    def test_changed_manifest_is_rewritten(self, tmp_path):
        path = str(tmp_path / "Beach Week.json")
        write_if_changed(path, build_manifest(_album(), _items(), ["main"]))
        os.utime(path, (1_000_000, 1_000_000))
        assert write_if_changed(path, build_manifest(_album(), _items(), ["main", "alex"])) is True
        assert os.stat(path).st_mtime > 1_000_000
        assert json.load(open(path, encoding="utf-8"))["subscribed_by"] == ["main", "alex"]

    def test_failed_write_leaves_the_old_manifest_and_no_temp_file(self, tmp_path):
        path = str(tmp_path / "Beach Week.json")
        write_if_changed(path, build_manifest(_album(), [], ["main"]))
        before = open(path, "rb").read()
        with patch("os.replace", side_effect=OSError("disk full")), pytest.raises(OSError):
            write_if_changed(path, build_manifest(_album(), _items(), ["main"]))
        assert open(path, "rb").read() == before
        assert os.listdir(tmp_path) == ["Beach Week.json"]


class TestMarkRemoved:
    def test_vanished_item_marked_once_and_kept(self):
        old = _items()[:2]
        gone = mark_removed(old, {"S2"}, "2026-12-05")
        assert [i.id for i in gone] == ["S1"]
        assert gone[0].removed == "2026-12-05"
        assert gone[0].file == "Shared Albums/Beach Week/IMG_8812.JPG"
        # Seen missing again later: the first date stands.
        again = mark_removed(gone, set(), "2026-12-20")
        assert again[0].removed == "2026-12-05"

    def test_listed_items_are_not_returned(self):
        assert mark_removed(_items(), {"S1", "S2", "S3", "S4"}, "2026-12-05") == []

    def test_deleted_album_keeps_folder_and_manifest_with_created_added_removed(self, tmp_path):
        folder = tmp_path / "Shared Albums" / "Beach Week"
        folder.mkdir(parents=True)
        photo = folder / "IMG_8812.JPG"
        photo.write_bytes(b"x")
        path = str(tmp_path / "Shared Albums" / "Beach Week.json")
        write_if_changed(path, build_manifest(_album(), _items()[:1], ["main"]))

        # The album vanishes from iCloud: nothing is listed any more.
        album = _album(removed="2026-12-09")
        gone = mark_removed(read_items(path) or [], set(), "2026-12-09")
        assert write_if_changed(path, build_manifest(album, gone, ["main"])) is True

        manifest = json.load(open(path, encoding="utf-8"))
        assert (manifest["created"], manifest["added"], manifest["removed"]) == (
            "2024-06-30T19:04:00Z",
            "2026-12-01",
            "2026-12-09",
        )
        assert manifest["items"][0]["removed"] == "2026-12-09"
        assert photo.read_bytes() == b"x"


class TestReadItems:
    def test_round_trip(self, tmp_path):
        path = str(tmp_path / "Beach Week.json")
        write_if_changed(path, build_manifest(_album(), _items(), ["main"]))
        assert read_items(path) == _items()

    def test_missing_manifest_gives_none_and_is_not_set_aside(self, tmp_path):
        assert read_items(str(tmp_path / "nope.json")) is None
        assert os.listdir(tmp_path) == []

    @pytest.mark.parametrize("content", ["{not json", "[]", '{"items": "no"}', '{"album": "Beach Week"}', "\xff\xfe"])
    def test_corrupt_manifest_is_set_aside_with_a_warning(self, tmp_path, content, caplog):
        path = tmp_path / "Beach Week.json"
        path.write_bytes(content.encode("latin-1"))
        assert read_items(str(path)) is None
        assert not path.exists()
        assert (tmp_path / "Beach Week.json.corrupt").read_bytes() == content.encode("latin-1")
        assert "could not be read" in caplog.text

    def test_an_earlier_set_aside_manifest_is_never_overwritten(self, tmp_path):
        path = tmp_path / "Beach Week.json"
        for number, content in enumerate(["{first", "{second", "{third"]):
            path.write_text(content)
            assert read_items(str(path)) is None, number
        names = {p.name: p.read_text() for p in tmp_path.iterdir()}
        assert names == {
            "Beach Week.json.corrupt": "{first",
            "Beach Week.json.corrupt.1": "{second",
            "Beach Week.json.corrupt.2": "{third",
        }

    def test_corrupt_manifest_that_cannot_be_moved_still_gives_none(self, tmp_path, caplog):
        path = tmp_path / "Beach Week.json"
        path.write_text("{not json")
        with patch("os.replace", side_effect=OSError("read-only")):
            assert read_items(str(path)) is None
        assert "Could not set the unreadable manifest aside" in caplog.text

    def test_read_manifest_can_leave_a_corrupt_file_alone(self, tmp_path):
        path = tmp_path / "Beach Week.json"
        path.write_text("{not json")
        assert read_manifest(str(path), set_aside=False) is None
        assert path.exists()

    def test_other_io_errors_are_raised_not_treated_as_empty(self, tmp_path):
        folder = tmp_path / "Beach Week.json"
        folder.mkdir()
        with pytest.raises(OSError):
            read_items(str(folder))

    def test_one_bad_item_does_not_drop_the_rest(self, tmp_path, caplog):
        path = tmp_path / "Beach Week.json"
        good = {"id": "S1", "file": "a.JPG", "removed": "2026-12-05"}
        path.write_text(json.dumps({"items": [good, {"no": "id"}, "junk", {"id": "S3", "file": None}]}))
        assert read_items(str(path)) == [
            ManifestItem(id="S1", file="a.JPG", removed="2026-12-05"),
            ManifestItem(id="S3", file=None),
        ]
        assert "Skipped 2 unreadable item(s)" in caplog.text

    def test_empty_manifest_gives_empty_list(self, tmp_path):
        path = tmp_path / "m.json"
        path.write_text(json.dumps({"items": []}))
        assert read_items(str(path)) == []

    def test_unknown_keys_are_ignored(self, tmp_path):
        path = tmp_path / "m.json"
        path.write_text(json.dumps({"items": [{"id": "S1", "file": None, "later": 1}]}))
        assert read_items(str(path)) == [ManifestItem(id="S1", file=None)]


class TestRecognitionKeys:
    def test_fingerprint_and_size_are_written_and_read_back(self, tmp_path):
        item = ManifestItem(id="S1", file="Shared Albums/Beach Week/a.JPG", fingerprint="fp-beach-1", size=0)
        manifest = build_manifest(_album(), [item], ["main"])
        assert manifest["items"][0]["fingerprint"] == "fp-beach-1"
        assert manifest["items"][0]["size"] == 0, "a zero size is still written"
        path = str(tmp_path / "m.json")
        write_if_changed(path, manifest)
        assert read_items(path) == [item]


class TestRepointManifest:
    def test_rewrites_only_paths_under_the_old_folder(self, tmp_path):
        path = str(tmp_path / "Hike.json")
        items = [
            ManifestItem(id="S1", file="Shared Albums/Beach Week/a.JPG", live_video="Shared Albums/Beach Week/a.MOV"),
            ManifestItem(id="S2", file="Shared Albums/Hike/b.JPG"),
            ManifestItem(id="S3", file=None),
        ]
        write_if_changed(path, build_manifest(_album(), items, ["main"]))
        assert repoint_manifest(path, "Shared Albums/Beach Week", "Shared Albums/Beach") is True
        read = read_items(path)
        assert [i.file for i in read] == ["Shared Albums/Beach/a.JPG", "Shared Albums/Hike/b.JPG", None]
        assert read[0].live_video == "Shared Albums/Beach/a.MOV"
        # Nothing else moved: a second run finds nothing to change.
        assert repoint_manifest(path, "Shared Albums/Beach Week", "Shared Albums/Beach") is False

    def test_unknown_fields_and_odd_items_survive(self, tmp_path):
        path = tmp_path / "m.json"
        path.write_text(json.dumps({"items": [{"id": "S1", "file": "A/x.JPG", "later": 7}, "junk"], "extra": 1}))
        assert repoint_manifest(str(path), "A", "B") is True
        data = json.loads(path.read_text())
        assert data["items"] == [{"id": "S1", "file": "B/x.JPG", "later": 7}, "junk"]
        assert data["extra"] == 1

    def test_a_missing_or_unreadable_manifest_is_left_alone(self, tmp_path):
        assert repoint_manifest(str(tmp_path / "nope.json"), "A", "B") is False
        bad = tmp_path / "bad.json"
        bad.write_text("{not json")
        assert repoint_manifest(str(bad), "A", "B") is False
        assert bad.read_text() == "{not json", "not set aside: it is another album's"


def test_unavailable_is_written_and_read_back(tmp_path):
    item = ManifestItem(id="S1", file=None, unavailable="not offered by Apple")
    path = str(tmp_path / "m.json")
    write_if_changed(path, build_manifest(_album(), [item], ["main"]))
    assert read_items(path) == [item]
    assert build_manifest(_album(), [ManifestItem(id="S2", file=None)], [])["items"][0].get("unavailable") is None
