"""Tests for planning one copy of each shared album photo."""

import os
from dataclasses import replace
from datetime import timedelta

import pytest

from src.shared_albums import plan as plan_module
from src.shared_albums.manifest import ManifestItem
from src.shared_albums.plan import Plan, Planner, known_from_items, photo_keys, register
from src.shared_albums.state import SharedAlbumsState
from tests.shared_albums_fakes import TAKEN, FakeAsset, album_state, entries_of, entry, index_of


def _state(**folders):
    state = SharedAlbumsState(path="unused")
    for guid, folder in folders.items():
        state.albums[guid] = album_state(guid, folder)
    return state


def _run(relisted, state=None, index=None, existing=None, root=None, names=None):
    """Plan the albums in order, as the step does, and merge what each one decided."""
    state = state or _state(A1="Beach Week", A2="Hike")
    planner = Planner(index, existing or {}, root)
    merged = Plan()
    for guid, assets in relisted.items():
        one = planner.plan_album(guid, state.albums[guid].folder, assets, names)
        merged.downloads += one.downloads
        merged.unsure += one.unsure
        merged.items.update(one.items)
        merged.broken.update(one.broken)
    return merged


class TestAcrossAlbums:
    def test_same_fingerprint_in_two_albums_downloads_once(self):
        result = _run({"A1": [FakeAsset("S1")], "A2": [FakeAsset("S9", size=900)]})
        assert [d.rel_path for d in result.downloads] == ["Shared Albums/Beach Week/IMG_8812.JPG"]
        assert result.items["A2"][0].file == "Shared Albums/Beach Week/IMG_8812.JPG"
        assert result.items["A2"][0].in_library is False

    def test_same_second_and_size_is_one_photo(self):
        first = FakeAsset("S1", fingerprint=None)
        again = FakeAsset("S2", fingerprint=None, filename="IMG_8812 copy.JPG")
        result = _run({"A1": [first], "A2": [again]})
        assert len(result.downloads) == 1
        assert result.items["A2"][0].file == result.items["A1"][0].file

    def test_same_second_different_size_and_name_are_two(self):
        first = FakeAsset("S1", fingerprint=None)
        other = FakeAsset("S2", fingerprint=None, filename="IMG_9000.JPG", size=2000)
        result = _run({"A1": [first], "A2": [other]})
        assert len(result.downloads) == 2
        assert result.items["A2"][0].match is None

    def test_same_second_same_name_different_size_flagged(self):
        first = FakeAsset("S1", fingerprint=None)
        edited = FakeAsset("S2", fingerprint=None, size=2000)
        result = _run({"A1": [first], "A2": [edited]})
        assert [d.rel_path for d in result.downloads] == [
            "Shared Albums/Beach Week/IMG_8812.JPG",
            "Shared Albums/Hike/IMG_8812.JPG",
        ]
        assert result.items["A2"][0].match == "possible duplicate"
        assert result.items["A1"][0].match is None

    def test_a_photo_an_earlier_cycle_downloaded_is_not_fetched_again(self):
        existing = {}
        register(
            existing,
            "fp-beach-1",
            int(TAKEN.timestamp()),
            1000,
            "IMG_8812",
            "Shared Albums/Beach Week/IMG_8812.JPG",
        )
        result = _run({"A2": [FakeAsset("S1")]}, existing=existing)
        assert result.downloads == []
        assert result.items["A2"][0].file == "Shared Albums/Beach Week/IMG_8812.JPG"

    def test_existing_dict_is_not_changed(self):
        existing = {}
        _run({"A1": [FakeAsset("S1")]}, existing=existing)
        assert existing == {}


class TestOddAssets:
    class Odd:
        """An asset whose fields cannot be read."""

        id = "S7"
        position = 1

        @property
        def filename(self):
            msg = "odd"
            raise ValueError(msg)

    def test_one_odd_asset_is_noted_and_the_rest_of_the_album_is_planned(self):
        result = _run({"A1": [self.Odd(), FakeAsset("S1", position=2)]})
        assert [d.rel_path for d in result.downloads] == ["Shared Albums/Beach Week/IMG_8812.JPG"]
        odd, fine = result.items["A1"]
        assert (odd.id, odd.file, odd.unavailable) == ("S7", None, None)
        assert fine.file == "Shared Albums/Beach Week/IMG_8812.JPG"
        assert result.broken == {"A1": 1}

    def test_an_asset_with_no_readable_id_leaves_no_item(self):
        class Worse(self.Odd):
            @property
            def id(self):
                msg = "odd"
                raise ValueError(msg)

            @property
            def position(self):
                raise ValueError

        result = _run({"A1": [Worse(), FakeAsset("S1", position=2)]})
        assert [i.id for i in result.items["A1"]] == ["S1"]
        assert result.broken == {"A1": 1}

    def test_an_unreadable_live_photo_queues_neither_still_nor_video(self):
        live = {"size": 500, "type": "com.apple.quicktime-movie"}
        bad = FakeAsset("S1", live_video=live)
        bad.size = None
        bad.created = "not a date"
        result = _run({"A1": [bad]})
        assert result.downloads == []
        assert result.broken == {"A1": 1}


class TestAgainstTheLibrary:
    def test_library_match_by_time_and_name_skips_download(self):
        asset = FakeAsset("S1", fingerprint="different")
        result = _run({"A1": [asset]}, index=index_of({}))
        item = result.items["A1"][0]
        assert result.downloads == []
        assert (item.file, item.in_library, item.match) == ("Sam/2025/07/04/IMG_8812.HEIC", True, "time and name")

    def test_an_edited_library_photo_never_stands_in_for_the_album_copy(self):
        """The album shows the edit; the library keeps the original. Matching by time and name would
        leave the edit backed up nowhere, so the album copy is downloaded."""
        result = _run({"A1": [FakeAsset("S1", fingerprint="different")]}, index=index_of({"edited": True}))
        assert len(result.downloads) == 1
        assert result.items["A1"][0].in_library is False
        assert result.unsure == []

    def test_a_fingerprint_match_holds_even_when_the_library_photo_was_edited_later(self):
        asset = FakeAsset("S1", filename="IMG_0001.JPG", created=TAKEN + timedelta(days=3))
        result = _run({"A1": [asset]}, index=index_of({"edited": True}))
        assert result.downloads == []
        assert result.items["A1"][0].match == "fingerprint"

    def test_library_fingerprint_match_skips_download(self):
        asset = FakeAsset("S1", filename="IMG_0001.JPG", created=TAKEN + timedelta(days=3))
        result = _run({"A1": [asset]}, index=index_of({}))
        assert result.downloads == []
        assert result.items["A1"][0].match == "fingerprint"

    def test_fingerprint_tier_can_be_switched_off(self, monkeypatch):
        monkeypatch.setattr(plan_module, "MATCH_BY_FINGERPRINT", False)
        asset = FakeAsset("S1", filename="IMG_0001.JPG", created=TAKEN + timedelta(days=3))
        result = _run({"A1": [asset]}, index=index_of({}))
        assert len(result.downloads) == 1
        # Tier 2 still works with it off.
        again = _run({"A1": [FakeAsset("S1", fingerprint="other")]}, index=index_of({}))
        assert again.items["A1"][0].match == "time and name"

    def test_only_original_entries_match(self):
        result = _run({"A1": [FakeAsset("S1")]}, index=index_of({"variant": "full"}))
        assert len(result.downloads) == 1
        assert result.unsure == []

    def test_best_library_copy_wins(self):
        index = index_of({"path": "Alex/small.HEIC", "pixels": 100}, {"path": "Sam/big.HEIC", "pixels": 9_000_000})
        result = _run({"A1": [FakeAsset("S1")]}, index=index)
        assert result.items["A1"][0].file == "Sam/big.HEIC"

    def test_household_contributor_without_match_still_downloads(self):
        asset = FakeAsset("S1", contributed_by="person-alex")
        result = _run(
            {"A1": [asset]},
            index=index_of({"taken": TAKEN + timedelta(days=9), "fingerprint": "no"}),
            names={"person-alex": "Alex"},
        )
        assert len(result.downloads) == 1
        assert result.items["A1"][0].added_by == "Alex"

    def test_unknown_contributor_is_left_unnamed(self):
        result = _run({"A1": [FakeAsset("S1")]})
        assert result.items["A1"][0].added_by is None

    def test_no_index_downloads_everything(self):
        result = _run(
            {"A1": [FakeAsset("S1"), FakeAsset("S2", fingerprint="b", size=5, filename="IMG_2.JPG")]},
            index=None,
        )
        assert len(result.downloads) == 2
        assert result.unsure == []

    def test_a_library_file_that_is_gone_is_not_a_match(self, tmp_path):
        (tmp_path / "Sam" / "2025" / "07" / "04").mkdir(parents=True)
        path = tmp_path / "Sam/2025/07/04/IMG_8812.HEIC"
        assert len(_run({"A1": [FakeAsset("S1")]}, index=index_of({}), root=str(tmp_path)).downloads) == 1
        path.write_bytes(b"")
        assert len(_run({"A1": [FakeAsset("S1")]}, index=index_of({}), root=str(tmp_path)).downloads) == 1, "empty file"
        path.write_bytes(b"x")
        assert _run({"A1": [FakeAsset("S1")]}, index=index_of({}), root=str(tmp_path)).downloads == []

    def test_kind_must_agree_for_a_time_and_name_match(self):
        movie = FakeAsset("S1", fingerprint="x", item_type="movie", filename="IMG_8812.MOV")
        result = _run({"A1": [movie]}, index=index_of({}))
        assert len(result.downloads) == 1


class TestUnsure:
    def test_same_second_other_name_is_queued_for_a_visual_check_and_downloaded(self):
        asset = FakeAsset("S1", fingerprint="x", filename="IMG_5555.JPG")
        result = _run({"A1": [asset]}, index=index_of({}))
        assert len(result.downloads) == 1
        assert [(a.id, e.path) for a, e in result.unsure] == [("S1", "Sam/2025/07/04/IMG_8812.HEIC")]

    def test_same_name_time_off_by_whole_hours_is_unsure(self):
        asset = FakeAsset("S1", fingerprint="x", created=TAKEN + timedelta(hours=7))
        result = _run({"A1": [asset]}, index=index_of({}))
        assert len(result.downloads) == 1
        assert len(result.unsure) == 1

    def test_same_name_far_in_time_is_not_unsure(self):
        asset = FakeAsset("S1", fingerprint="x", created=TAKEN + timedelta(days=2))
        assert _run({"A1": [asset]}, index=index_of({})).unsure == []

    def test_other_kind_at_the_same_second_is_not_unsure(self):
        movie = FakeAsset("S1", fingerprint="x", item_type="movie", filename="CLIP.MOV")
        assert _run({"A1": [movie]}, index=index_of({})).unsure == []

    def test_photo_without_a_capture_time_has_nothing_to_compare(self):
        result = _run({"A1": [FakeAsset("S1", created=None, fingerprint="x")]}, index=index_of({}))
        assert result.unsure == []
        assert result.items["A1"][0].taken is None


class TestFiles:
    def test_name_collision_gets_suffix(self):
        a = FakeAsset("S1", fingerprint="a", created=TAKEN)
        b = FakeAsset("S2", fingerprint="b", created=TAKEN + timedelta(days=1), size=7)
        c = FakeAsset("S3", fingerprint="c", created=TAKEN + timedelta(days=2), size=8)
        result = _run({"A1": [a, b, c]})
        assert [os.path.basename(d.rel_path) for d in result.downloads] == [
            "IMG_8812.JPG",
            "IMG_8812 (2).JPG",
            "IMG_8812 (3).JPG",
        ]

    def test_live_photo_downloads_still_and_video(self):
        live = {"size": 500, "type": "com.apple.quicktime-movie"}
        result = _run({"A1": [FakeAsset("S1", live_video=live)]})
        assert [(d.rel_path, d.version, d.size) for d in result.downloads] == [
            ("Shared Albums/Beach Week/IMG_8812.JPG", "original", 1000),
            ("Shared Albums/Beach Week/IMG_8812.MOV", "live_video", 500),
        ]
        assert result.items["A1"][0].live_video == "Shared Albums/Beach Week/IMG_8812.MOV"

    def test_live_video_with_an_mp4_type_and_a_suffixed_still(self):
        live = {"size": 500, "type": "public.mpeg-4"}
        a = FakeAsset("S1", fingerprint="a", live_video=live)
        b = FakeAsset(
            "S2",
            fingerprint="b",
            created=TAKEN + timedelta(days=1),
            size=7,
            live_video={"size": 5, "type": None},
        )
        result = _run({"A1": [a, b]})
        assert [os.path.basename(d.rel_path) for d in result.downloads] == [
            "IMG_8812.JPG",
            "IMG_8812.MP4",
            "IMG_8812 (2).JPG",
            "IMG_8812 (2).MOV",
        ]

    def test_a_library_still_without_its_own_video_gets_the_albums_video(self):
        live = {"size": 500, "type": "com.apple.quicktime-movie"}
        result = _run({"A1": [FakeAsset("S1", live_video=live)]}, index=index_of({}))
        assert [(d.rel_path, d.version) for d in result.downloads] == [
            ("Shared Albums/Beach Week/IMG_8812.MOV", "live_video"),
        ]
        item = result.items["A1"][0]
        assert item.in_library is True
        assert item.live_video == "Shared Albums/Beach Week/IMG_8812.MOV"

    def test_a_library_still_with_its_own_video_points_at_it(self):
        live = {"size": 500, "type": "com.apple.quicktime-movie"}
        index = index_of(
            {"asset_id": "L1"},
            {"path": "Sam/2025/07/04/IMG_8812.MOV", "kind": "video", "variant": "live_video", "asset_id": "L1"},
        )
        result = _run({"A1": [FakeAsset("S1", live_video=live)]}, index=index)
        assert result.downloads == []
        assert result.items["A1"][0].live_video == "Sam/2025/07/04/IMG_8812.MOV"

    def test_mtime_is_capture_time_else_date_added(self):
        result = _run(
            {"A1": [FakeAsset("S1"), FakeAsset("S2", fingerprint="b", created=None, size=3, filename="b.JPG")]},
        )
        assert result.downloads[0].mtime == TAKEN
        assert result.downloads[1].mtime.year == 2025 and result.downloads[1].mtime.day == 5

    def test_albums_keep_position_order(self):
        late = FakeAsset("S1", position=5, fingerprint="a", filename="a.JPG", size=1)
        early = FakeAsset(
            "S2",
            position=1,
            fingerprint="b",
            filename="b.JPG",
            size=2,
            created=TAKEN + timedelta(days=1),
        )
        unplaced = FakeAsset(
            "S3",
            position=None,
            fingerprint="c",
            filename="c.JPG",
            size=3,
            created=TAKEN + timedelta(days=2),
        )
        result = _run({"A1": [unplaced, late, early]})
        assert [i.id for i in result.items["A1"]] == ["S2", "S1", "S3"]

    def test_nameless_and_unsafe_file_names(self):
        nameless = FakeAsset("S1", filename=None, fingerprint="a")
        unsafe = FakeAsset(
            "S2",
            filename="../../etc/pass:wd?.JPG",
            fingerprint="b",
            size=3,
            created=TAKEN + timedelta(days=1),
        )
        movie = FakeAsset(
            "S3",
            filename=None,
            fingerprint="c",
            size=4,
            item_type="movie",
            created=TAKEN + timedelta(days=2),
        )
        names = [os.path.basename(d.rel_path) for d in _run({"A1": [nameless, unsafe, movie]}).downloads]
        assert names[0].startswith("Untitled-") and names[0].endswith(".JPG")
        assert names[1] == "pass_wd_.JPG"
        assert names[2].startswith("Untitled-") and names[2].endswith(".MOV")
        assert all("/" not in n for n in names)

    def test_manifest_item_facts(self):
        item = _run({"A1": [FakeAsset("S1")]}).items["A1"][0]
        assert item == ManifestItem(
            id="S1",
            file="Shared Albums/Beach Week/IMG_8812.JPG",
            added="2025-07-05T18:02:11Z",
            taken="2025-07-04T13:22:10Z",
            kind="photo",
            fingerprint="fp-beach-1",
            size=1000,
        )

    def test_naive_capture_times_are_read_as_utc(self):
        item = _run({"A1": [FakeAsset("S1", created=TAKEN.replace(tzinfo=None), added_date=None)]}).items["A1"][0]
        assert item.taken == "2025-07-04T13:22:10Z"
        assert item.added is None


class TestExistingFiles:
    def test_untracked_file_of_the_right_size_is_adopted(self, tmp_path):
        folder = tmp_path / "Shared Albums" / "Beach Week"
        folder.mkdir(parents=True)
        (folder / "IMG_8812.JPG").write_bytes(b"x" * 1000)
        result = _run({"A1": [FakeAsset("S1")]}, root=str(tmp_path))
        assert result.downloads == []
        assert result.items["A1"][0].file == "Shared Albums/Beach Week/IMG_8812.JPG"

    def test_untracked_file_of_another_size_is_left_and_the_new_one_is_suffixed(self, tmp_path):
        folder = tmp_path / "Shared Albums" / "Beach Week"
        folder.mkdir(parents=True)
        (folder / "IMG_8812.JPG").write_bytes(b"other")
        result = _run({"A1": [FakeAsset("S1")]}, root=str(tmp_path))
        assert [os.path.basename(d.rel_path) for d in result.downloads] == ["IMG_8812 (2).JPG"]

    def test_a_tracked_file_of_another_photo_is_never_adopted(self, tmp_path):
        folder = tmp_path / "Shared Albums" / "Beach Week"
        folder.mkdir(parents=True)
        (folder / "IMG_8812.JPG").write_bytes(b"x" * 1000)
        existing = {}
        register(existing, "someone-else", 1, 1000, "IMG_8812", "Shared Albums/Beach Week/IMG_8812.JPG")
        result = _run({"A1": [FakeAsset("S1", fingerprint="mine")]}, existing=existing, root=str(tmp_path))
        assert [os.path.basename(d.rel_path) for d in result.downloads] == ["IMG_8812 (2).JPG"]

    def test_a_folder_in_the_way_is_not_adopted(self, tmp_path):
        (tmp_path / "Shared Albums" / "Beach Week" / "IMG_8812.JPG").mkdir(parents=True)
        result = _run({"A1": [FakeAsset("S1")]}, root=str(tmp_path))
        assert [os.path.basename(d.rel_path) for d in result.downloads] == ["IMG_8812 (2).JPG"]


class TestKnownFromItems:
    def test_keys_come_from_manifest_items(self):
        items = [
            ManifestItem(
                id="S1",
                file="Shared Albums/Beach Week/IMG_8812.JPG",
                taken="2025-07-04T13:22:10Z",
                fingerprint="fp-beach-1",
                size=1000,
            ),
            ManifestItem(id="S2", file="Sam/IMG_1.HEIC", in_library=True, fingerprint="lib"),
            ManifestItem(id="S3", file=None, fingerprint="gone"),
            ManifestItem(id="S4", file="Elsewhere/IMG_2.JPG", fingerprint="not-ours"),
            ManifestItem(id="S5", file="Shared Albums/Hike/IMG_3.JPG", taken="not a date", size=5),
        ]
        known = known_from_items(items)
        second = int(TAKEN.timestamp())
        assert known["fp:fp-beach-1"] == "Shared Albums/Beach Week/IMG_8812.JPG"
        assert known[f"ts:{second}:1000"] == "Shared Albums/Beach Week/IMG_8812.JPG"
        assert known[f"nm:{second}:img_8812"] == "Shared Albums/Beach Week/IMG_8812.JPG"
        assert not any("lib" in k or "gone" in k or "not-ours" in k for k in known)
        assert len(known) == 3, "an item with no usable second or fingerprint adds nothing"

    def test_photo_keys(self):
        assert photo_keys("fp", 5, 9) == ["fp:fp", "ts:5:9"]
        assert photo_keys(None, None, 9) == []
        assert photo_keys(None, 5, None) == []


@pytest.mark.parametrize("name", ["Beach Week", "Hike"])
def test_plan_uses_each_albums_folder(name):
    state = _state(A1=name)
    assert _run({"A1": [FakeAsset("S1")]}, state=state).downloads[0].rel_path == f"Shared Albums/{name}/IMG_8812.JPG"


LIVE = {"size": 500, "type": "com.apple.quicktime-movie"}


class TestLivePhotosAcrossAlbumsAndCycles:
    def test_a_second_album_pointing_at_a_live_photo_carries_its_video(self):
        result = _run({"A1": [FakeAsset("S1", live_video=LIVE)], "A2": [FakeAsset("S9", live_video=LIVE)]})
        assert [d.version for d in result.downloads] == ["original", "live_video"], "fetched once"
        assert result.items["A2"][0].file == "Shared Albums/Beach Week/IMG_8812.JPG"
        assert result.items["A2"][0].live_video == "Shared Albums/Beach Week/IMG_8812.MOV"

    def test_a_relisted_album_keeps_the_video_of_a_photo_it_already_has(self):
        items = [
            ManifestItem(
                id="S1",
                file="Shared Albums/Beach Week/IMG_8812.JPG",
                live_video="Shared Albums/Beach Week/IMG_8812.MOV",
                taken="2025-07-04T13:22:10Z",
                fingerprint="fp-beach-1",
                size=1000,
            ),
        ]
        result = _run({"A1": [FakeAsset("S1", live_video=LIVE)]}, existing=known_from_items(items))
        assert result.downloads == []
        assert result.items["A1"][0].live_video == "Shared Albums/Beach Week/IMG_8812.MOV"

    def test_a_still_whose_video_is_missing_gets_the_video_fetched_again(self):
        items = [
            ManifestItem(
                id="S1",
                file="Shared Albums/Beach Week/IMG_8812.JPG",
                taken="2025-07-04T13:22:10Z",
                fingerprint="fp-beach-1",
                size=1000,
            ),
        ]
        result = _run({"A1": [FakeAsset("S1", live_video=LIVE)]}, existing=known_from_items(items))
        assert [(d.rel_path, d.version) for d in result.downloads] == [
            ("Shared Albums/Beach Week/IMG_8812.MOV", "live_video"),
        ]
        assert result.items["A1"][0].live_video == "Shared Albums/Beach Week/IMG_8812.MOV"

    def test_a_plain_photo_has_no_video(self):
        items = [ManifestItem(id="S1", file="Shared Albums/Beach Week/a.JPG", fingerprint="fp-beach-1")]
        result = _run({"A1": [FakeAsset("S1")]}, existing=known_from_items(items))
        assert result.items["A1"][0].live_video is None

    def test_known_from_items_registers_the_video(self):
        known = known_from_items(
            [ManifestItem(id="S1", file="Shared Albums/A/a.JPG", live_video="Shared Albums/A/a.MOV", fingerprint="fp")],
        )
        assert known["lv:Shared Albums/A/a.JPG"] == "Shared Albums/A/a.MOV"


class TestUnsureCandidates:
    def test_a_known_photo_is_also_checked_for_a_library_lookalike(self):
        existing = {}
        register(
            existing, "fp-beach-1", int(TAKEN.timestamp()), 1000, "IMG_5555", "Shared Albums/Beach Week/IMG_5555.JPG",
        )
        asset = FakeAsset("S1", filename="IMG_5555.JPG")
        result = _run({"A1": [asset]}, index=index_of({}), existing=existing)
        assert result.downloads == []
        assert [(a.id, e.path) for a, e in result.unsure] == [("S1", "Sam/2025/07/04/IMG_8812.HEIC")]

    def test_every_candidate_is_listed_best_first_and_capped(self):
        entries = [
            {"path": f"Lib/{n}.HEIC", "stem": f"OTHER_{n}", "pixels": n, "fingerprint": f"x{n}"} for n in range(1, 9)
        ]
        asset = FakeAsset("S1", fingerprint="nope", filename="IMG_5555.JPG")
        result = _run({"A1": [asset]}, index=index_of(*entries))
        paths = [e.path for _, e in result.unsure]
        assert paths == [f"Lib/{n}.HEIC" for n in range(8, 3, -1)]


class TestLibraryLiveVideo:
    def _library(self, with_video=True, root=None):
        from src.shared_albums.plan import Library

        index = index_of({"asset_id": "L1"})
        if with_video:
            index.add(entry(path="Sam/2025/07/04/IMG_8812.MOV", kind="video", fingerprint=None, pixels=0, variant="live_video", asset_id="L1"))
        return Library(index, root)

    def test_the_libraries_own_video_is_found_by_asset_id(self):
        library = self._library()
        entry = library.index.by_second(int(TAKEN.timestamp()), variant="original")[0]
        assert library.live_video(entry).path == "Sam/2025/07/04/IMG_8812.MOV"

    def test_no_video_entry_means_none(self):
        library = self._library(with_video=False)
        assert library.live_video(entries_of(library.index)[0]) is None

    def test_another_assets_video_is_not_this_ones(self):
        library = self._library()
        other = replace(entries_of(library.index)[0], asset_id="L2")
        assert library.live_video(other) is None
        assert library.live_video(replace(other, asset_id="")) is None

    def test_a_video_file_that_is_gone_is_not_found(self, tmp_path):
        library = self._library(root=str(tmp_path))
        entry = library.index.by_second(int(TAKEN.timestamp()), variant="original")[0]
        assert library.live_video(entry) is None

    def test_without_an_index_there_is_nothing(self):
        from src.shared_albums.plan import Library

        assert Library(None, None).live_video(entries_of(self._library().index)[0]) is None
