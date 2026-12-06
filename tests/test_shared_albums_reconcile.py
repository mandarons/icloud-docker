"""Tests for the reconcile: the only place Shared Albums ever removes a file."""

import os
from dataclasses import replace
from datetime import timedelta
from unittest.mock import MagicMock

import pytest

from src import recycle_bin
from src.shared_albums import plan as plan_module
from src.shared_albums.manifest import ManifestItem
from src.shared_albums.photo_index import PhotoIndex
from src.shared_albums.reconcile import reconcile
from src.shared_albums.state import SharedAlbumsState
from tests.shared_albums_fakes import TAKEN, entry

STILL = "Shared Albums/Beach Week/IMG_8812.JPG"
VIDEO = "Shared Albums/Beach Week/IMG_8812.MOV"
LIBRARY_STILL = "Sam/2025/07/04/IMG_8812.HEIC"
LIBRARY_VIDEO = "Sam/2025/07/04/IMG_8812.MOV"
TAKEN_ISO = "2025-07-04T13:22:10Z"


def _write(root, rel, content=b"x" * 1000):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(content)
    return path


class Scene:
    """A photos folder with an album copy of one photo, and the state that says it is ours."""

    def __init__(self, tmp_path, library_copy=True, live=False):
        self.root = str(tmp_path / "photos")
        self.state = SharedAlbumsState(path="unused")
        self.state.written = {STILL}
        _write(self.root, STILL)
        if live:
            self.state.written.add(VIDEO)
            _write(self.root, VIDEO, b"v" * 40)
        self.item = ManifestItem(
            id="S1",
            file=STILL,
            live_video=VIDEO if live else None,
            taken=TAKEN_ISO,
            kind="photo",
            fingerprint="album-fp",
            size=1000,
        )
        self.index = PhotoIndex("unused")
        if library_copy:
            self.add_library_copy()

    def add_library_copy(self, **overrides):
        found = entry(**{"path": LIBRARY_STILL, "fingerprint": "library-fp", "asset_id": "L1", **overrides})
        self.index.add(found)
        _write(self.root, found.path, b"original" * 100)

    def add_library_video(self):
        self.index.add(entry(path=LIBRARY_VIDEO, kind="video", fingerprint=None, pixels=0, variant="live_video", asset_id="L1"))
        _write(self.root, LIBRARY_VIDEO, b"lv" * 50)

    def run(self, items=None, safe=True, bin_=None, just_written=frozenset(), index="scene"):
        items = {"A1": [self.item]} if items is None else items
        return reconcile(
            self.state,
            items,
            self.index if index == "scene" else index,
            self.root,
            bin_,
            safe,
            just_written,
        )

    def exists(self, rel):
        return os.path.exists(os.path.join(self.root, rel))


class TestRemoval:
    def test_the_album_copy_goes_and_the_item_points_at_the_library_original(self, tmp_path):
        scene = Scene(tmp_path)
        result, items = scene.run()
        assert (result.removed, result.repointed, result.changed) == (1, 1, {"A1"})
        assert not scene.exists(STILL)
        assert scene.exists(LIBRARY_STILL)
        item = items["A1"][0]
        assert (item.file, item.in_library, item.match) == (LIBRARY_STILL, True, "time and name")
        assert STILL not in scene.state.written

    def test_it_goes_through_the_recycle_bin_when_there_is_one(self, tmp_path):
        scene = Scene(tmp_path)
        bin_ = recycle_bin.RecycleBin(str(tmp_path / "app"), "photos")
        result, _ = scene.run(bin_=bin_)
        assert result.removed == 1
        assert not scene.exists(STILL)
        moved = list((tmp_path / "app").rglob("IMG_8812.JPG"))
        assert len(moved) == 1
        assert "Shared Albums" in moved[0].parts and moved[0].read_bytes() == b"x" * 1000

    def test_tier_one_matches_on_the_fingerprint(self, tmp_path):
        scene = Scene(tmp_path, library_copy=False)
        scene.add_library_copy(taken=TAKEN + timedelta(days=9), stem="OTHER", fingerprint="album-fp")
        _, items = scene.run()
        assert items["A1"][0].match == "fingerprint"
        assert not scene.exists(STILL)

    def test_with_the_fingerprint_tier_off_only_tier_two_matches(self, tmp_path, monkeypatch):
        monkeypatch.setattr(plan_module, "MATCH_BY_FINGERPRINT", False)
        scene = Scene(tmp_path, library_copy=False)
        scene.add_library_copy(taken=TAKEN + timedelta(days=9), stem="OTHER", fingerprint="album-fp")
        result, _ = scene.run()
        assert result.removed == 0
        assert scene.exists(STILL)

    def test_a_suffixed_album_name_still_matches_by_its_plain_name(self, tmp_path):
        scene = Scene(tmp_path)
        scene.state.written = {"Shared Albums/Beach Week/IMG_8812 (2).JPG"}
        _write(scene.root, "Shared Albums/Beach Week/IMG_8812 (2).JPG")
        item = ManifestItem(**{**scene.item.__dict__, "file": "Shared Albums/Beach Week/IMG_8812 (2).JPG"})
        result, _ = scene.run({"A1": [item]})
        assert result.removed == 1

    def test_a_time_zone_shifted_copy_that_looks_the_same_matches_but_one_that_said_no_or_nothing_does_not(self, tmp_path):
        scene = Scene(tmp_path, library_copy=False)
        # Same name, a whole number of hours apart: a time zone, not a different photo.
        scene.add_library_copy(taken=TAKEN + timedelta(hours=7), fingerprint="other", asset_id="L9")
        assert scene.run()[0].removed == 0
        scene.state.pairs["S1|L9"] = False
        assert scene.run()[0].removed == 0
        scene.state.pairs["S1|L9"] = True
        result, items = scene.run()
        assert result.removed == 1
        assert items["A1"][0].match == "looked the same"

    def test_a_burst_that_looks_alike_never_lets_the_album_copy_go(self, tmp_path):
        # Same capture second, another name: burst frames look alike, so a look never decides.
        scene = Scene(tmp_path, library_copy=False)
        scene.add_library_copy(stem="DSC_0001", fingerprint="other", asset_id="L9")
        scene.state.pairs["S1|L9"] = True
        result, items = scene.run()
        assert result.removed == 0
        assert scene.exists(STILL)
        item = items["A1"][0]
        assert (item.file, item.in_library, item.match) == (STILL, False, "possible duplicate")
        assert result.changed == {"A1"}
        # Said once: the hint is already there, so nothing changes the next time.
        again, _ = scene.run(items)
        assert again.changed == set()

    def test_minutes_apart_or_another_name_is_not_a_time_zone(self, tmp_path):
        scene = Scene(tmp_path, library_copy=False)
        scene.add_library_copy(taken=TAKEN + timedelta(hours=3, minutes=1), asset_id="L9", fingerprint="other")
        scene.add_library_copy(
            taken=TAKEN + timedelta(hours=3), stem="DSC_0001", path="Sam/other.HEIC", asset_id="L8", fingerprint="o2",
        )
        scene.state.pairs["S1|L9"] = True
        scene.state.pairs["S1|L8"] = True
        assert scene.run()[0].removed == 0

    def test_a_verdict_for_another_pair_does_not_count(self, tmp_path):
        scene = Scene(tmp_path, library_copy=False)
        scene.add_library_copy(stem="DSC_0001", fingerprint="other", asset_id="L9")
        scene.state.pairs["S2|L9"] = True
        scene.state.pairs["S1|L8"] = True
        assert scene.run()[0].removed == 0

    def test_only_original_library_files_match(self, tmp_path):
        scene = Scene(tmp_path, library_copy=False)
        scene.add_library_copy(variant="full", path="Sam/edit.JPG")
        assert scene.run()[0].removed == 0
        assert scene.exists(STILL)


class TestGuards:
    def test_nothing_is_removed_unless_safe(self, tmp_path):
        scene = Scene(tmp_path)
        result, items = scene.run(safe=False)
        assert (result.removed, result.repointed) == (0, 0)
        assert scene.exists(STILL)
        assert items["A1"][0] == scene.item

    def test_nothing_is_removed_without_an_index(self, tmp_path):
        scene = Scene(tmp_path)
        assert scene.run(index=None)[0].removed == 0
        assert scene.exists(STILL)

    def test_a_file_we_did_not_write_is_never_removed(self, tmp_path):
        scene = Scene(tmp_path)
        scene.state.written = set()  # adopted, or from before this was tracked
        assert scene.run()[0].removed == 0
        assert scene.exists(STILL)

    def test_a_file_downloaded_this_cycle_is_left_for_the_next(self, tmp_path):
        scene = Scene(tmp_path)
        assert scene.run(just_written={STILL})[0].removed == 0
        assert scene.exists(STILL)

    def test_a_missing_library_file_is_not_a_match(self, tmp_path):
        scene = Scene(tmp_path)
        os.remove(os.path.join(scene.root, LIBRARY_STILL))
        assert scene.run()[0].removed == 0
        assert scene.exists(STILL)

    def test_an_empty_library_file_is_not_a_match(self, tmp_path):
        scene = Scene(tmp_path)
        open(os.path.join(scene.root, LIBRARY_STILL), "wb").close()
        assert scene.run()[0].removed == 0
        assert scene.exists(STILL)

    def test_a_library_path_that_is_a_folder_or_a_link_is_not_a_match(self, tmp_path):
        scene = Scene(tmp_path)
        full = os.path.join(scene.root, LIBRARY_STILL)
        os.remove(full)
        os.makedirs(full)
        assert scene.run()[0].removed == 0
        os.rmdir(full)
        _write(scene.root, "elsewhere.bin", b"real")
        os.symlink(os.path.join(scene.root, "elsewhere.bin"), full)
        assert scene.run()[0].removed == 0
        assert scene.exists(STILL)

    def test_a_library_path_that_is_the_album_copy_itself_is_not_a_match(self, tmp_path):
        scene = Scene(tmp_path, library_copy=False)
        scene.item = replace(scene.item, size=None)  # the library entry's write below changes the file's size
        scene.add_library_copy(path=STILL)  # the index says a library holds this very file
        result, items = scene.run()
        assert result.removed == 0
        assert scene.exists(STILL)
        assert items["A1"][0].file == STILL

    def test_a_library_path_that_reaches_the_album_copy_by_a_link_or_another_case_is_not_a_match(self, tmp_path):
        scene = Scene(tmp_path, library_copy=False)
        scene.item = replace(scene.item, size=None)
        os.symlink(os.path.join(scene.root, "Shared Albums"), os.path.join(scene.root, "Sam"))
        scene.add_library_copy(path="Sam/Beach Week/IMG_8812.JPG")
        scene.index.add(entry(path="SHARED ALBUMS/BEACH WEEK/img_8812.jpg", fingerprint=None, pixels=5))
        assert scene.run()[0].removed == 0
        assert scene.exists(STILL)

    def test_an_album_copy_that_changed_size_is_left_alone(self, tmp_path):
        scene = Scene(tmp_path)
        _write(scene.root, STILL, b"someone's own edit")
        assert scene.run()[0].removed == 0
        assert scene.exists(STILL)

    def test_a_missing_album_copy_is_not_removed_or_repointed(self, tmp_path):
        scene = Scene(tmp_path)
        os.remove(os.path.join(scene.root, STILL))
        result, items = scene.run()
        assert (result.removed, result.repointed) == (0, 0)
        assert items["A1"][0] == scene.item

    @pytest.mark.parametrize("path", ["Sam/2025/07/04/IMG_8812.HEIC", "Shared Albums/../Sam/2025/07/04/IMG_8812.HEIC"])
    def test_nothing_outside_the_shared_albums_folder_is_ever_removed(self, tmp_path, path):
        scene = Scene(tmp_path)
        scene.state.written = {path}
        item = ManifestItem(**{**scene.item.__dict__, "file": path})
        assert scene.run({"A1": [item]})[0].removed == 0
        assert scene.exists(LIBRARY_STILL)

    def test_an_item_already_pointing_at_the_library_is_not_touched(self, tmp_path):
        scene = Scene(tmp_path)
        item = ManifestItem(**{**scene.item.__dict__, "file": LIBRARY_STILL, "in_library": True})
        result, items = scene.run({"A1": [item]})
        assert result.removed == 0
        assert items["A1"][0] == item

    def test_a_failed_removal_repoints_nothing(self, tmp_path):
        scene = Scene(tmp_path)
        bin_ = MagicMock()
        bin_.discard.side_effect = OSError("locked")
        result, items = scene.run(bin_=bin_)
        assert (result.removed, result.repointed) == (0, 0)
        assert items["A1"][0] == scene.item
        assert scene.exists(STILL)
        assert STILL in scene.state.written

    def test_the_callers_items_are_not_changed(self, tmp_path):
        scene = Scene(tmp_path)
        given = {"A1": [scene.item]}
        scene.run(given)
        assert given["A1"][0] == scene.item


class TestSeveralItemsOnOneFile:
    def test_every_item_pointing_at_the_file_must_match_and_all_are_repointed(self, tmp_path):
        scene = Scene(tmp_path)
        other = ManifestItem(**{**scene.item.__dict__, "id": "S9"})
        result, items = scene.run({"A1": [scene.item], "A2": [other]})
        assert (result.removed, result.repointed, result.changed) == (1, 2, {"A1", "A2"})
        assert items["A2"][0].file == LIBRARY_STILL

    def test_one_item_that_does_not_match_keeps_the_file_for_everyone(self, tmp_path):
        scene = Scene(tmp_path)
        stranger = ManifestItem(
            **{**scene.item.__dict__, "id": "S9", "taken": "2024-01-01T00:00:00Z", "fingerprint": "z"},
        )
        result, items = scene.run({"A1": [scene.item], "A2": [stranger]})
        assert result.removed == 0
        assert scene.exists(STILL)
        assert items["A1"][0] == scene.item

    def test_a_vanished_item_also_points_at_the_file_and_is_repointed(self, tmp_path):
        scene = Scene(tmp_path)
        vanished = ManifestItem(**{**scene.item.__dict__, "id": "S9", "removed": "2026-12-05"})
        _, items = scene.run({"A1": [scene.item, vanished]})
        assert [i.file for i in items["A1"]] == [LIBRARY_STILL, LIBRARY_STILL]
        assert items["A1"][1].removed == "2026-12-05"


class TestLivePhotoVideo:
    def test_the_video_goes_only_when_the_library_photo_has_its_own(self, tmp_path):
        scene = Scene(tmp_path, live=True)
        scene.add_library_video()
        result, items = scene.run()
        assert (result.removed, result.repointed) == (2, 1)
        assert not scene.exists(VIDEO)
        assert (items["A1"][0].file, items["A1"][0].live_video) == (LIBRARY_STILL, LIBRARY_VIDEO)
        assert VIDEO not in scene.state.written

    def test_without_a_library_video_the_album_video_stays_and_stays_pointed_at(self, tmp_path):
        scene = Scene(tmp_path, live=True)
        result, items = scene.run()
        assert (result.removed, result.repointed) == (1, 1)
        assert not scene.exists(STILL)
        assert scene.exists(VIDEO)
        assert (items["A1"][0].file, items["A1"][0].live_video) == (LIBRARY_STILL, VIDEO)
        assert VIDEO in scene.state.written

    def test_a_library_video_that_is_empty_does_not_count(self, tmp_path):
        scene = Scene(tmp_path, live=True)
        scene.add_library_video()
        open(os.path.join(scene.root, LIBRARY_VIDEO), "wb").close()
        _, items = scene.run()
        assert scene.exists(VIDEO)
        assert items["A1"][0].live_video == VIDEO

    def test_a_video_is_removed_later_once_the_library_has_one(self, tmp_path):
        scene = Scene(tmp_path, live=True)
        scene.run()  # the still goes; the video stays
        scene.item = scene.run()[1]["A1"][0]
        scene.add_library_video()
        result, items = scene.run({"A1": [scene.item]})
        assert result.removed == 1
        assert not scene.exists(VIDEO)
        assert items["A1"][0].live_video == LIBRARY_VIDEO

    def test_a_video_two_items_share_goes_only_if_both_have_a_library_video(self, tmp_path):
        scene = Scene(tmp_path, live=True)
        scene.add_library_video()
        stranger = ManifestItem(
            **{**scene.item.__dict__, "id": "S9", "taken": "2024-01-01T00:00:00Z", "fingerprint": "z"},
        )
        result, _ = scene.run({"A1": [scene.item], "A2": [stranger]})
        assert result.removed == 0
        assert scene.exists(VIDEO)

    def test_a_video_we_did_not_write_is_never_removed(self, tmp_path):
        scene = Scene(tmp_path, live=True)
        scene.add_library_video()
        scene.state.written.discard(VIDEO)
        scene.run()
        assert scene.exists(VIDEO)

    def test_a_library_video_that_is_the_album_video_itself_is_not_a_match(self, tmp_path):
        scene = Scene(tmp_path, live=True)
        scene.index.add(entry(path=VIDEO, kind="video", fingerprint=None, pixels=0, variant="live_video", asset_id="L1"))
        result, items = scene.run()
        assert scene.exists(VIDEO)
        assert items["A1"][0].live_video == VIDEO
        assert result.removed == 1, "only the still went"

    def test_a_failed_video_removal_leaves_it_pointed_at(self, tmp_path):
        scene = Scene(tmp_path, live=True)
        scene.add_library_video()
        bin_ = MagicMock()
        bin_.discard.side_effect = [None, OSError("locked")]
        _, items = scene.run(bin_=bin_)
        assert items["A1"][0].live_video == VIDEO


def test_a_library_file_that_vanishes_between_the_match_and_the_delete_is_not_a_match(tmp_path):
    from unittest.mock import patch

    scene = Scene(tmp_path)
    real_getsize = os.path.getsize
    calls = []

    def flaky(path):
        if str(path).endswith(".HEIC"):
            calls.append(path)
            if len(calls) > 1:  # the first look (matching) sees it; the stat at delete time does not
                msg = "gone between the checks"
                raise OSError(msg)
        return real_getsize(path)

    with patch("src.shared_albums.reconcile.os.path.getsize", side_effect=flaky):
        assert scene.run()[0].removed == 0
    assert len(calls) == 2
    assert scene.exists(STILL)
