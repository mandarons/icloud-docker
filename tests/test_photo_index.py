"""Tests for the photo index and its recording during the photo pass."""

import contextlib
import json
import os
import shutil
import types
from datetime import UTC, datetime
from unittest.mock import patch

import pytest

import tests
from src import read_config, sync_photos
from src.photo_download_manager import collect_download_task, execute_download_task, generate_photo_path
from src.shared_albums import photo_index
from src.shared_albums.photo_index import PhotoIndex, Recorder
from tests import data
from tests.shared_albums_fakes import TAKEN, entries_of, entry

SECOND = int(TAKEN.timestamp())


def _add(index, **overrides):
    index.add(entry(**overrides))


def _photo(
    name="IMG_8812.JPG",
    size=4,
    item_type="image",
    fingerprint="fp-beach-1",
    created=TAKEN,
    dimensions=(4000, 3000),
):
    fields = {}
    if fingerprint is not None:
        fields["resOriginalFingerprint"] = {"value": fingerprint}
    return types.SimpleNamespace(
        id=f"ID-{name}",
        filename=name,
        created=created,
        item_type=item_type,
        dimensions=dimensions,
        versions={"original": {"type": "public.jpeg", "size": size}},
        _master_record={"recordName": f"ID-{name}", "fields": fields},
    )


class TestPhotoIndexFile:
    def test_index_round_trip(self, tmp_path):
        path = str(tmp_path / "photo-index.json")
        index = PhotoIndex(path)
        _add(index)
        _add(index, path="Alex/IMG_0001.MOV", stem="IMG_0001", kind="video", fingerprint=None, pixels=0)
        index.mark_complete({"PrimarySync"})
        index.save()
        loaded = PhotoIndex.load(path)
        assert [e.path for e in loaded.by_second(SECOND)] == ["Sam/2025/07/04/IMG_8812.HEIC", "Alex/IMG_0001.MOV"]
        assert loaded.by_fingerprint("fp-beach-1")[0].stem == "IMG_8812"
        assert loaded.by_fingerprint("nothing") == []
        assert loaded.by_second(SECOND + 1) == []
        assert loaded.complete_for({"PrimarySync"})
        assert not loaded.complete_for({"PrimarySync", "SharedLibrary"})
        assert [os.path.basename(p) for p in os.listdir(tmp_path)] == ["photo-index.json"]

    def test_variant_filter_returns_only_originals(self):
        index = PhotoIndex("unused")
        _add(index)
        _add(index, path="Sam/IMG_8812 edit.JPG", variant="full")
        assert [e.variant for e in index.by_second(SECOND)] == ["original", "full"]
        assert [e.variant for e in index.by_second(SECOND, variant="original")] == ["original"]
        assert [e.variant for e in index.by_fingerprint("fp-beach-1", variant="full")] == ["full"]
        assert index.by_fingerprint("fp-beach-1", variant="original")[0].path == "Sam/2025/07/04/IMG_8812.HEIC"

    def test_adding_the_same_file_twice_keeps_one_entry(self):
        index = PhotoIndex("unused")
        _add(index)
        _add(index)
        assert len(index.by_second(SECOND)) == 1

    def test_index_other_version_loads_none(self, tmp_path):
        path = tmp_path / "photo-index.json"
        path.write_text(json.dumps({"version": 99, "complete": [], "entries": {}}))
        assert PhotoIndex.load(str(path)) is None

    @pytest.mark.parametrize(
        "content",
        ["{not json", "[]", '{"version": 1}', '{"version":1,"complete":[],"entries":{"1":[{"x":1}]}}'],
    )
    def test_index_corrupt_loads_none(self, tmp_path, content):
        path = tmp_path / "photo-index.json"
        path.write_text(content)
        assert PhotoIndex.load(str(path)) is None

    def test_asset_id_round_trips(self, tmp_path):
        index = PhotoIndex(str(tmp_path / "photo-index.json"))
        _add(index, asset_id="ID-1")
        index.save()
        assert entries_of(PhotoIndex.load(index.path))[0].asset_id == "ID-1"

    @pytest.mark.parametrize("version", [1, 2, 3])
    def test_index_from_an_earlier_format_loads_none(self, tmp_path, version):
        # 1 had no variant, 2 had no asset ids, 3 kept entries by capture second.
        path = tmp_path / "photo-index.json"
        path.write_text(json.dumps({"version": version, "complete": ["PrimarySync"], "entries": {}}))
        assert PhotoIndex.load(str(path)) is None

    def test_missing_index_loads_none(self, tmp_path):
        assert PhotoIndex.load(str(tmp_path / "nope.json")) is None

    def test_failed_save_leaves_no_temp_file(self, tmp_path):
        index = PhotoIndex(str(tmp_path / "photo-index.json"))
        with (
            patch("src.shared_albums.photo_index.os.replace", side_effect=OSError("disk full")),
            pytest.raises(OSError),
        ):
            index.save()
        assert os.listdir(tmp_path) == []

    def test_default_path_is_beside_the_other_state_files(self):
        from src.web_signals import _state_path

        assert os.path.dirname(photo_index.default_path()) == os.path.dirname(_state_path())
        assert photo_index.default_path().endswith("photo-index.json")


class TestRecording:
    def _recorder(self, tmp_path):
        recorder = Recorder(PhotoIndex(str(tmp_path / "photo-index.json")), root=str(tmp_path))
        recorder.set_library("PrimarySync")
        return recorder

    def test_existing_file_is_recorded_with_the_path_the_pass_computed(self, tmp_path):
        recorder = self._recorder(tmp_path)
        photo = _photo(
            "IMG_0001.JPG",
            size=4,
            fingerprint="fp-existing",
            created=datetime(2025, 7, 4, 13, 22, 11, tzinfo=UTC),
        )
        path = generate_photo_path(photo, "original", str(tmp_path), None)
        with open(path, "wb") as f:
            f.write(b"data")
        with photo_index.recording(recorder):
            assert collect_download_task(photo, "original", str(tmp_path), set(), None, None) is None
        entry = recorder.index.by_fingerprint("fp-existing")[0]
        assert entry.path == os.path.relpath(path, str(tmp_path))
        assert (entry.library, entry.stem, entry.kind, entry.pixels, entry.taken, entry.variant) == (
            "PrimarySync",
            "IMG_0001",
            "photo",
            12_000_000,
            SECOND + 1,
            "original",
        )

    def test_an_edited_photo_is_recorded_as_edited(self, tmp_path):
        recorder = self._recorder(tmp_path)
        plain, edited = _photo("IMG_0001.JPG"), _photo("IMG_0002.JPG", fingerprint="fp-2")
        edited._asset_record = {"fields": {"resJPEGFullRes": {"value": {}}}}  # noqa: SLF001
        plain._asset_record = {"fields": {}}  # noqa: SLF001
        with photo_index.recording(recorder):
            for photo in (plain, edited):
                path = generate_photo_path(photo, "original", str(tmp_path), None)
                with open(path, "wb") as f:
                    f.write(b"data")
                collect_download_task(photo, "original", str(tmp_path), set(), None, None)
        assert recorder.index.by_fingerprint("fp-beach-1")[0].edited is False
        assert recorder.index.by_fingerprint("fp-2")[0].edited is True

    def test_new_file_is_recorded_only_after_it_is_written(self, tmp_path):
        recorder = self._recorder(tmp_path)
        photo = _photo("IMG_0002.JPG", size=9, fingerprint="fp-new")
        with photo_index.recording(recorder):
            task = collect_download_task(photo, "original", str(tmp_path), set(), None, None)
        assert task is not None
        assert recorder.index.by_fingerprint("fp-new") == []  # queued, not yet downloaded
        with patch("src.photo_download_manager.download_photo_from_server", return_value=True):
            assert execute_download_task(task) is True
        assert recorder.index.by_fingerprint("fp-new")[0].path == os.path.relpath(task.photo_path, str(tmp_path))

    def test_failed_download_leaves_no_entry_and_marks_the_library_incomplete(self, tmp_path):
        recorder = self._recorder(tmp_path)
        photo = _photo("IMG_0002.JPG", size=9, fingerprint="fp-new")
        with photo_index.recording(recorder):
            task = collect_download_task(photo, "original", str(tmp_path), set(), None, None)
        with patch("src.photo_download_manager.download_photo_from_server", return_value=False):
            assert execute_download_task(task) is False
        assert entries_of(recorder.index) == []
        recorder.finish(["PrimarySync"], set())
        assert not recorder.index.complete_for({"PrimarySync"})

    def test_download_that_raises_marks_the_library_incomplete(self, tmp_path):
        recorder = self._recorder(tmp_path)
        photo = _photo("IMG_0002.JPG", size=9)
        with photo_index.recording(recorder):
            task = collect_download_task(photo, "original", str(tmp_path), set(), None, None)
        with patch("src.photo_download_manager.download_photo_from_server", side_effect=RuntimeError("boom")):
            assert execute_download_task(task) is False
        recorder.finish(["PrimarySync"], set())
        assert not recorder.index.complete_for({"PrimarySync"})

    def test_hardlinked_file_is_recorded(self, tmp_path):
        recorder = self._recorder(tmp_path)
        photo = _photo("IMG_0004.JPG", size=9, fingerprint="fp-link")
        with photo_index.recording(recorder):
            task = collect_download_task(photo, "original", str(tmp_path), set(), None, None)
        task.hardlink_source = "elsewhere"
        with patch("src.photo_download_manager.create_hardlink", return_value=True):
            assert execute_download_task(task) is True
        assert recorder.index.by_fingerprint("fp-link")

    def test_only_the_original_is_indexed(self, tmp_path):
        recorder = self._recorder(tmp_path)
        for size in ("thumb", "medium", "original_alt", "full", "live_video_medium", "live_video_thumb"):
            recorder.record(_photo(), size, f"x/{size}.JPG")
        assert entries_of(recorder.index) == []
        recorder.record(_photo(), "original", "x/IMG_8812.JPG")
        assert [e.variant for e in entries_of(recorder.index)] == ["original"]

    def test_entries_carry_the_library_asset_id(self, tmp_path):
        recorder = self._recorder(tmp_path)
        recorder.record(_photo("IMG_0001.JPG"), "original", "x/IMG_0001.JPG")
        assert entries_of(recorder.index)[0].asset_id == "ID-IMG_0001.JPG"

    def test_a_live_photos_own_video_is_indexed_apart_from_photos(self, tmp_path):
        recorder = self._recorder(tmp_path)
        recorder.record(_photo("IMG_0001.HEIC"), "original", str(tmp_path / "x" / "IMG_0001.HEIC"))
        recorder.record(_photo("IMG_0001.HEIC"), "live_video_original", str(tmp_path / "x" / "IMG_0001.MOV"))
        video = recorder.index.by_second(SECOND, variant="live_video")
        assert [(e.path, e.kind, e.asset_id) for e in video] == [("x/IMG_0001.MOV", "video", "ID-IMG_0001.HEIC")]
        assert [e.path for e in recorder.index.by_second(SECOND, variant="original")] == ["x/IMG_0001.HEIC"]

    def test_a_pass_without_a_recorder_does_nothing(self, tmp_path):
        photo_index.set_library("PrimarySync")
        assert photo_index.current() is None
        task = collect_download_task(_photo(size=9), "original", str(tmp_path), set(), None, None)
        assert task.recorder is None
        with patch("src.photo_download_manager.download_photo_from_server", return_value=False):
            assert execute_download_task(task) is False

    def test_recording_needs_a_library(self):
        recorder = Recorder(PhotoIndex("unused"))
        recorder.record(_photo(), "original", "IMG_8812.JPG")
        assert entries_of(recorder.index) == []

    def test_photo_without_a_capture_time_is_skipped(self, tmp_path):
        recorder = self._recorder(tmp_path)
        recorder.record(_photo(created=datetime.fromtimestamp(0, tz=UTC)), "original", "IMG_8812.JPG")
        assert entries_of(recorder.index) == []

    def test_movie_is_a_video_and_missing_details_are_tolerated(self, tmp_path):
        recorder = self._recorder(tmp_path)
        recorder.record(
            _photo("MOV_0001.MOV", item_type="movie", fingerprint=None, dimensions=None),
            "original",
            "MOV_0001.MOV",
        )
        entry = recorder.index.by_second(SECOND)[0]
        assert (entry.kind, entry.fingerprint, entry.pixels) == ("video", None, 0)

    def test_unreadable_photo_is_skipped_quietly(self, tmp_path):
        recorder = self._recorder(tmp_path)
        recorder.record(_photo(name=None), "original", "x")  # no filename (some GoPro videos)
        assert entries_of(recorder.index) == []

    def test_without_a_root_the_path_is_kept_as_given(self):
        recorder = Recorder(PhotoIndex("unused"))
        recorder.set_library("PrimarySync")
        recorder.record(_photo(), "original", "Sam/IMG_8812.JPG")
        assert recorder.index.by_second(SECOND)[0].path == "Sam/IMG_8812.JPG"


class TestContext:
    def test_recorder_is_current_only_inside_the_pass(self):
        recorder = Recorder(PhotoIndex("unused"))
        assert photo_index.current() is None
        with photo_index.recording(recorder):
            assert photo_index.current() is recorder
            photo_index.set_library("PrimarySync")
            assert recorder.library == "PrimarySync"
        assert photo_index.current() is None

    def test_recorder_is_cleared_when_the_pass_raises(self):
        with pytest.raises(RuntimeError), photo_index.recording(Recorder(PhotoIndex("unused"))):
            msg = "pass failed"
            raise RuntimeError(msg)
        assert photo_index.current() is None


class TestFinish:
    def test_finish_marks_only_libraries_that_finished_and_saves(self, tmp_path):
        recorder = Recorder(PhotoIndex(str(tmp_path / "photo-index.json")))
        recorder.finish(["PrimarySync", "SharedSync-1"], {"SharedSync-1"})
        loaded = PhotoIndex.load(recorder.index.path)
        assert loaded.complete_for({"PrimarySync"})
        assert not loaded.complete_for({"SharedSync-1"})

    def test_a_failed_download_bars_every_library_but_the_index_is_still_saved(self, tmp_path):
        recorder = Recorder(PhotoIndex(str(tmp_path / "photo-index.json")))
        recorder.note_failure()
        recorder.finish(["PrimarySync", "SharedSync-1"], set())
        loaded = PhotoIndex.load(recorder.index.path)
        assert not loaded.complete_for({"PrimarySync"})
        assert not loaded.complete_for({"SharedSync-1"})

    def test_unwritable_index_warns_and_does_not_raise(self, tmp_path, caplog):
        recorder = Recorder(PhotoIndex(str(tmp_path / "photo-index.json")))
        with patch.object(PhotoIndex, "save", side_effect=OSError("read-only")):
            recorder.finish(["PrimarySync"], set())
        assert "Could not write the photo index" in caplog.text


class TestPhotoPass:
    """The whole photo pass, against the mocked iCloud service."""

    @pytest.fixture
    def run(self, tmp_path):
        config = read_config(config_path=tests.CONFIG_PATH)
        config["photos"]["destination"] = str(tmp_path / "photos")
        config["photos"]["filters"]["libraries"] = ["PrimarySync"]
        index_path = str(tmp_path / "state" / "photo-index.json")

        def _run(shared_albums, filters=None, patches=()):
            config["photos"]["shared_albums"] = shared_albums
            config["photos"]["filters"].update(filters or {})
            service = data.ICloudPyServiceMock(data.AUTHENTICATED_USER, data.VALID_PASSWORD)
            with contextlib.ExitStack() as stack:
                stack.enter_context(patch("src.shared_albums.photo_index.default_path", return_value=index_path))
                for p in patches:
                    stack.enter_context(p)
                sync_photos.sync_photos(config=config, photos=service.photos)
            return index_path

        yield _run
        if os.path.isdir(tests.TEMP_DIR):
            shutil.rmtree(tests.TEMP_DIR)

    def test_pass_writes_the_index_when_on(self, run):
        index = PhotoIndex.load(run(True, filters={"albums": None}))
        assert index is not None
        assert index.complete_for({"PrimarySync"})
        assert entries_of(index), "the mocked library's photos are indexed"
        assert all(not os.path.isabs(e.path) for e in entries_of(index))
        assert {e.variant for e in entries_of(index)} == {"original"}, "medium and thumb copies are not indexed"

    def test_photo_pass_writes_no_index_when_off(self, run):
        for value in (False, None):
            assert not os.path.exists(run(value))
        assert photo_index.current() is None

    def test_index_incomplete_when_a_library_failed(self, run):
        def fail(*args, **kwargs):
            kwargs["failed_libraries"].add("PrimarySync")
            return 0, 0

        index = PhotoIndex.load(
            run(
                True,
                filters={"albums": None},
                patches=[patch("src.sync_photos._sync_albums_by_configuration", side_effect=fail)],
            ),
        )
        assert not index.complete_for({"PrimarySync"})

    def test_index_incomplete_when_a_download_failed(self, run):
        failing = patch("src.photo_download_manager.download_photo_from_server", return_value=False)
        index = PhotoIndex.load(run(True, filters={"albums": None}, patches=[failing]))
        assert not index.complete_for({"PrimarySync"})

    def test_a_pass_that_raises_saves_no_index_and_clears_the_recorder(self, run):
        boom = patch("src.sync_photos._sync_albums_by_configuration", side_effect=RuntimeError("boom"))
        with pytest.raises(RuntimeError):
            run(True, patches=[boom])
        assert photo_index.current() is None
