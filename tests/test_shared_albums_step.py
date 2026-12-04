"""Tests for the Shared Albums step: the whole cycle, with duck-typed icloudpy fakes."""

import json
import os
from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from icloudpy.exceptions import ICloudPyServiceNotActivatedException

import tests
from src import read_config, sync, web_signals
from src.shared_albums import SHARED_ALBUMS_FOLDER, photo_index, step
from src.shared_albums.photo_index import PhotoIndex
from src.shared_albums.state import SharedAlbumsState
from src.shared_albums.step import SharedAlbumsResult, sync_shared_albums
from tests.shared_albums_fakes import TAKEN, FakeAsset, FakeSharedAlbum, FakeSharedStreams, entry

DAY = timedelta(days=1)
NO_SERVICE = "no sharedstreams"


class Env:
    """A photos folder, state files, and a way to run one cycle."""

    def __init__(self, tmp_path):
        self.photos = str(tmp_path / "photos")
        self.state_path = str(tmp_path / "state" / "shared-albums.json")
        self.index_path = str(tmp_path / "state" / "photo-index.json")
        self.config = {"photos": {"destination": self.photos, "shared_albums": True}}
        self.root = os.path.join(self.photos, "Shared Albums")

    def cycle(self, service, config=None, photos=None):
        api = SimpleNamespace(shared_albums=service, photos=photos)
        with (
            patch("src.shared_albums.state.state_file_path", return_value=self.state_path),
            patch("src.shared_albums.photo_index.default_path", return_value=self.index_path),
        ):
            return sync_shared_albums(config or self.config, api, self.photos)

    def state(self):
        return SharedAlbumsState.load(self.state_path)

    def manifest(self, folder):
        with open(os.path.join(self.root, f"{folder}.json"), encoding="utf-8") as f:
            return json.load(f)

    def path(self, *parts):
        return os.path.join(self.photos, *parts)

    def library_copy(self, path="Sam/2025/IMG_8813.HEIC", present=True, complete=False, **fields):
        """Leave the library as a photo pass would: the file on disk and a fresh index that lists it.

        Without ``present`` the file is removed and the index lists nothing. ``complete`` says the
        pass finished the library. Returns the file's full path.
        """
        full = self.path(*path.split("/"))
        index = PhotoIndex(self.index_path)
        if present:
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "wb") as f:
                f.write(b"full size original")
            stem = os.path.splitext(os.path.basename(path))[0]
            index.add(entry(path=path, **{"taken": TAKEN + DAY, "stem": stem, "fingerprint": "other-fp", **fields}))
        elif os.path.exists(full):
            os.remove(full)
        if complete:
            index.mark_complete({"PrimarySync"})
        index.save()
        return full


@pytest.fixture
def env(tmp_path):
    step._missing_service_logged = False  # noqa: SLF001
    return Env(tmp_path)


def _beach():
    return FakeSharedAlbum(
        "A1",
        "Beach Week",
        ctag="t1",
        assets=[
            FakeAsset("S1", position=1),
            FakeAsset("S2", filename="IMG_8813.JPG", fingerprint="fp2", created=TAKEN + DAY, size=50, position=2),
        ],
    )


def _hike():
    return FakeSharedAlbum(
        "A2",
        "Hike",
        ctag="t5",
        owner_first_name="Alex",
        owner_person_id="person-alex",
        assets=[
            FakeAsset("S9", position=1),  # the same photo as the beach album's S1
            FakeAsset("S3", filename="IMG_9000.JPG", fingerprint="fp3", created=TAKEN + 2 * DAY, size=60, position=2),
        ],
    )


def _fails(message="reset", only=None, error=ConnectionError):
    """An asset ``body`` that raises for every version, or only for ``only``; other versions get their bytes."""

    def body(version):
        if only is not None and version != only:
            return b"x" * 1000
        raise error(message)

    return body


class TestOffAndMissing:
    def test_step_off_by_default_does_nothing(self, env):
        class Untouchable:
            def __getattr__(self, name):
                raise AssertionError(name)

        for config in ({"photos": {}}, {"photos": {"shared_albums": False}}, {}):
            with patch("src.shared_albums.state.state_file_path", return_value=env.state_path):
                assert sync_shared_albums(config, Untouchable(), env.photos) is None
        assert not os.path.exists(env.photos)
        assert not os.path.exists(env.state_path)

    def test_an_old_icloudpy_is_said_once_and_skipped(self, env, caplog):
        api = SimpleNamespace()
        with patch("src.web_signals.record_shared_albums_problem") as told:
            assert sync_shared_albums(env.config, api, env.photos) is None
            assert sync_shared_albums(env.config, api, env.photos) is None
        assert caplog.text.count("too old to read them") == 1
        assert not os.path.exists(env.photos)
        told.assert_called_with("unavailable")

    def test_an_error_reading_the_album_list_raises_and_changes_nothing(self, env):
        service = FakeSharedStreams([_beach()])
        service.error = OSError("down")
        with pytest.raises(OSError):
            env.cycle(service)
        assert not os.path.exists(env.state_path)
        assert not os.path.exists(env.root)


class TestCycle:
    def test_first_cycle_downloads_once_and_writes_manifests(self, env):
        beach, hike = _beach(), _hike()
        result = env.cycle(FakeSharedStreams([beach, hike]))

        assert result == SharedAlbumsResult(albums=2, new=3, failed=0)
        assert sorted(os.listdir(os.path.join(env.root, "Beach Week"))) == ["IMG_8812.JPG", "IMG_8813.JPG"]
        assert os.listdir(os.path.join(env.root, "Hike")) == ["IMG_9000.JPG"], (
            "the shared photo is not downloaded twice"
        )
        beach_items = env.manifest("Beach Week")["items"]
        assert [i["file"] for i in beach_items] == [
            "Shared Albums/Beach Week/IMG_8812.JPG",
            "Shared Albums/Beach Week/IMG_8813.JPG",
        ]
        assert beach_items[0]["added_by"] == "Sam"
        hike_items = env.manifest("Hike")["items"]
        assert hike_items[0]["file"] == "Shared Albums/Beach Week/IMG_8812.JPG"
        assert hike_items[1]["file"] == "Shared Albums/Hike/IMG_9000.JPG"
        manifest = env.manifest("Hike")
        assert (manifest["album"], manifest["owner"], manifest["subscribed_by"], manifest["removed"]) == (
            "Hike",
            "Alex",
            ["main"],
            None,
        )
        assert manifest["created"] == "2025-07-04T13:22:10Z"
        state = env.state()
        assert state.rootctag == "r1"
        assert (state.albums["A1"].ctag, state.albums["A2"].ctag) == ("t1", "t5")

    def test_an_unchanged_cycle_lists_nothing_and_leaves_manifests_alone(self, env):
        beach, hike = _beach(), _hike()
        service = FakeSharedStreams([beach, hike])
        env.cycle(service)
        manifest_path = os.path.join(env.root, "Beach Week.json")
        os.utime(manifest_path, (1_000_000, 1_000_000))

        result = env.cycle(service)

        assert result == SharedAlbumsResult(albums=2, new=0, failed=0)
        assert (beach.listed, hike.listed) == (1, 1)
        assert os.stat(manifest_path).st_mtime == 1_000_000

    def test_a_changed_album_adds_only_the_new_photo(self, env):
        beach = _beach()
        service = FakeSharedStreams([beach])
        env.cycle(service)
        beach.ctag = "t2"
        beach.assets_list.append(
            FakeAsset("S4", filename="IMG_8814.JPG", fingerprint="fp4", created=TAKEN + 3 * DAY, size=70, position=3),
        )
        asset_requests = [a.requests for a in beach.assets_list]

        result = env.cycle(service)

        assert result.new == 1
        assert [len(r) for r in asset_requests[:2]] == [1, 1], "photos already here are not fetched again"
        assert [i["id"] for i in env.manifest("Beach Week")["items"]] == ["S1", "S2", "S4"]

    def test_excluded_albums_are_skipped(self, env):
        config = {"photos": {"destination": env.photos, "shared_albums": {"exclude": ["Hike"]}}}
        result = env.cycle(FakeSharedStreams([_beach(), _hike()]), config=config)
        assert result.albums == 1
        assert not os.path.exists(os.path.join(env.root, "Hike"))
        assert "A2" not in env.state().albums

    def test_library_photo_is_pointed_at_not_downloaded(self, env):
        env.library_copy()

        result = env.cycle(FakeSharedStreams([_beach()]))

        assert result.new == 1
        assert os.listdir(os.path.join(env.root, "Beach Week")) == ["IMG_8812.JPG"]
        item = env.manifest("Beach Week")["items"][1]
        assert (item["file"], item["in_library"], item["match"]) == ("Sam/2025/IMG_8813.HEIC", True, "time and name")

    def test_a_missing_index_downloads_everything(self, env):
        assert not os.path.exists(env.index_path)
        assert env.cycle(FakeSharedStreams([_beach()])).new == 2

    def test_workers_follow_the_configured_threads(self, env):
        config = {"app": {"max_threads": 2}, "photos": {"destination": env.photos, "shared_albums": True}}
        assert env.cycle(FakeSharedStreams([_beach(), _hike()]), config=config).new == 3


class TestFailures:
    def test_page_error_leaves_that_album_as_it_was_and_the_rest_proceeds(self, env):
        beach, hike = _beach(), _hike()
        hike.error = TimeoutError("page 3")
        service = FakeSharedStreams([beach, hike])

        result = env.cycle(service)

        assert result == SharedAlbumsResult(albums=2, new=2, failed=1)
        state = env.state()
        assert state.albums["A2"].ctag is None
        assert state.rootctag is None, "the cursor moves only after a cycle with no failure"
        assert not os.path.exists(os.path.join(env.root, "Hike.json"))

        hike.error = None
        again = env.cycle(service)
        assert again.new == 1
        assert env.state().albums["A2"].ctag == "t5"
        assert env.state().rootctag == "r1"
        assert os.path.exists(os.path.join(env.root, "Hike.json"))

    def test_failed_download_is_honest_in_the_manifest_and_retried(self, env):
        beach = _beach()
        beach.assets_list[1].body = _fails()
        service = FakeSharedStreams([beach])

        result = env.cycle(service)

        assert result == SharedAlbumsResult(albums=1, new=1, failed=1)
        assert [i["file"] for i in env.manifest("Beach Week")["items"]] == [
            "Shared Albums/Beach Week/IMG_8812.JPG",
            None,
        ]
        assert env.state().albums["A1"].ctag is None, "not saved, so the next cycle lists it again"
        assert env.state().rootctag is None

        beach.assets_list[1].body = None
        retry = env.cycle(service)

        assert retry.new == 1
        assert env.manifest("Beach Week")["items"][1]["file"] == "Shared Albums/Beach Week/IMG_8813.JPG"
        assert env.state().albums["A1"].ctag == "t1"

    def test_failed_live_photo_video_is_cleared_too(self, env):
        live = {"size": 40, "type": "com.apple.quicktime-movie"}
        album = FakeSharedAlbum("A1", "Beach Week", assets=[FakeAsset("S1", live_video=live, body=_fails(only="live_video"))])
        result = env.cycle(FakeSharedStreams([album]))
        assert result.failed == 1
        item = env.manifest("Beach Week")["items"][0]
        assert item["file"] == "Shared Albums/Beach Week/IMG_8812.JPG"
        assert "live_video" not in item


class TestGoneAndBack:
    def test_gone_album_files_stay(self, env):
        beach, hike = _beach(), _hike()
        service = FakeSharedStreams([beach, hike])
        env.cycle(service)
        service.albums = [beach]
        service.rootctag = "r2"

        result = env.cycle(service)

        assert result.albums == 1
        assert os.path.exists(env.path("Shared Albums", "Hike", "IMG_9000.JPG"))
        manifest = env.manifest("Hike")
        today = env.state().albums["A2"].removed
        assert today is not None
        assert (manifest["created"], manifest["added"], manifest["removed"]) == ("2025-07-04T13:22:10Z", today, today)
        assert all(item["removed"] == today for item in manifest["items"])
        assert manifest["items"][1]["file"] == "Shared Albums/Hike/IMG_9000.JPG"
        assert os.path.exists(env.path("Shared Albums", "Beach Week", "IMG_8812.JPG"))

        # Reported once: a later cycle changes nothing.
        os.utime(os.path.join(env.root, "Hike.json"), (1_000_000, 1_000_000))
        env.cycle(service)
        assert os.stat(os.path.join(env.root, "Hike.json")).st_mtime == 1_000_000

    def test_an_album_that_comes_back_is_listed_again(self, env):
        beach, hike = _beach(), _hike()
        service = FakeSharedStreams([beach, hike])
        env.cycle(service)
        service.albums = [beach]
        env.cycle(service)
        service.albums = [beach, hike]

        result = env.cycle(service)

        assert result.new == 0
        assert hike.listed == 2
        assert env.state().albums["A2"].removed is None
        manifest = env.manifest("Hike")
        assert manifest["removed"] is None
        assert [i.get("removed") for i in manifest["items"]] == [None, None]

    def test_an_album_that_comes_back_but_cannot_be_listed_stays_marked_until_it_can(self, env):
        beach, hike = _beach(), _hike()
        service = FakeSharedStreams([beach, hike])
        env.cycle(service)
        service.albums = [beach]
        env.cycle(service)
        hike.error = TimeoutError("page 2")
        service.albums = [beach, hike]
        env.cycle(service)
        assert env.state().albums["A2"].removed is not None
        hike.error = None
        env.cycle(service)
        assert env.state().albums["A2"].removed is None

    def test_a_lost_state_recovers_dates_from_manifests(self, env):
        service = FakeSharedStreams([_beach()])
        env.cycle(service)
        added = env.state().albums["A1"].added
        os.remove(env.state_path)
        with patch("src.shared_albums.step.datetime") as clock:
            clock.now.return_value = SimpleNamespace(date=lambda: SimpleNamespace(isoformat=lambda: "2099-01-01"))
            env.cycle(service)
        assert env.state().albums["A1"].added == added


class TestRename:
    def test_a_renamed_album_moves_its_folder_and_manifests_follow(self, env):
        beach, hike = _beach(), _hike()
        service = FakeSharedStreams([beach, hike])
        env.cycle(service)
        beach.name = "Beach Week 2025"

        env.cycle(service)

        assert os.path.exists(env.path("Shared Albums", "Beach Week 2025", "IMG_8812.JPG"))
        assert not os.path.exists(env.path("Shared Albums", "Beach Week"))
        assert not os.path.exists(os.path.join(env.root, "Beach Week.json"))
        renamed = env.manifest("Beach Week 2025")
        assert renamed["album"] == "Beach Week 2025"
        assert renamed["items"][0]["file"] == "Shared Albums/Beach Week 2025/IMG_8812.JPG"
        # The other album's item that points at the moved file follows it.
        assert env.manifest("Hike")["items"][0]["file"] == "Shared Albums/Beach Week 2025/IMG_8812.JPG"
        assert env.state().albums["A1"].folder == "Beach Week 2025"
        assert beach.listed == 1, "a rename alone does not list the album again"

    def test_a_rename_onto_an_existing_folder_keeps_the_old_one(self, env):
        beach = _beach()
        service = FakeSharedStreams([beach])
        env.cycle(service)
        os.makedirs(env.path("Shared Albums", "Beach Week 2025"))
        beach.name = "Beach Week 2025"

        env.cycle(service)

        assert env.state().albums["A1"].folder == "Beach Week"
        assert env.state().albums["A1"].name == "Beach Week 2025"
        assert os.path.exists(env.path("Shared Albums", "Beach Week", "IMG_8812.JPG"))

    def test_two_albums_with_one_name_get_the_owner_in_the_later_one(self, env):
        first = _beach()
        second = FakeSharedAlbum(
            "A3",
            "Beach Week",
            ctag="t9",
            owner_first_name="Alex",
            assets=[FakeAsset("S7", fingerprint="fp7", created=TAKEN + 5 * DAY, size=80)],
        )
        env.cycle(FakeSharedStreams([first, second]))
        assert os.path.exists(env.path("Shared Albums", "Beach Week (Alex)", "IMG_8812.JPG"))
        assert os.path.exists(os.path.join(env.root, "Beach Week (Alex).json"))


class TestReporting:
    def test_the_dashboard_hears_about_the_cycle(self, env):
        with patch(
            "src.web_signals._state_path",
            return_value=os.path.join(os.path.dirname(env.state_path), "last.json"),
        ):
            env.cycle(FakeSharedStreams([_beach(), _hike()]))
            recorded = web_signals.get_sync_state("photos")["shared_albums"]
        assert (recorded["albums"], recorded["new"], recorded["failed"]) == (2, 3, 0)
        assert recorded["completed_at"] > 0

    def test_the_photo_index_module_is_not_left_recording(self, env):
        env.cycle(FakeSharedStreams([_beach()]))
        assert photo_index.current() is None


class TestInSyncLoop:
    @pytest.fixture
    def config(self, tmp_path):
        config = deepcopy(read_config(config_path=tests.CONFIG_PATH))
        config["app"]["root"] = str(tmp_path)
        return config

    def test_photo_pass_runs_the_step_after_the_photos(self, config):
        calls = []
        with (
            patch("src.sync.sync_photos.sync_photos", side_effect=lambda **kw: calls.append("photos")),
            patch("src.sync._perform_shared_albums", side_effect=lambda *a: calls.append("shared albums")),
        ):
            stats = sync._perform_photos_sync(config, SimpleNamespace(photos=object()), sync.SyncState(), 15)  # noqa: SLF001
        assert stats is not None
        assert calls == ["photos", "shared albums"]

    def test_album_files_never_count_as_photo_downloads(self, config):
        def step(_config, _api, destination):
            album = os.path.join(destination, SHARED_ALBUMS_FOLDER, "Beach Week")
            os.makedirs(album)
            with open(os.path.join(album, "IMG_1.JPG"), "wb") as f:
                f.write(b"x")

        with (
            patch("src.sync.sync_photos.sync_photos"),
            patch("src.sync._perform_shared_albums", side_effect=step),
        ):
            stats = sync._perform_photos_sync(config, SimpleNamespace(photos=object()), sync.SyncState(), 15)  # noqa: SLF001
        assert stats.photos_downloaded == 0
        assert SHARED_ALBUMS_FOLDER not in stats.albums_synced

    def test_step_error_does_not_fail_photo_pass(self, config, caplog):
        with patch(
            "src.shared_albums.step.sync_shared_albums",
            side_effect=RuntimeError("https://example.invalid/secret-token"),
        ):
            with patch("src.web_signals.record_shared_albums_problem") as told:
                sync._perform_shared_albums(config, SimpleNamespace(), "photos")  # noqa: SLF001
        assert "RuntimeError" in caplog.text
        assert "secret-token" not in caplog.text
        told.assert_called_once_with("failed")

    def test_step_runs_through_the_loop_helper(self, config):
        with patch("src.shared_albums.step.sync_shared_albums") as run:
            sync._perform_shared_albums(config, "api", "photos")  # noqa: SLF001
        run.assert_called_once_with(config, "api", "photos")


class TestEdges:
    def test_an_album_without_a_creation_date_has_none_recorded(self, env):
        album = FakeSharedAlbum("A1", "Beach Week", assets=[FakeAsset("S1")], created=None)
        env.cycle(FakeSharedStreams([album]))
        assert env.manifest("Beach Week")["created"] is None
        assert env.state().albums["A1"].created is None

    def test_a_naive_creation_time_is_read_as_utc(self, env):
        album = FakeSharedAlbum("A1", "Beach Week", assets=[FakeAsset("S1")], created=TAKEN.replace(tzinfo=None))
        env.cycle(FakeSharedStreams([album]))
        assert env.manifest("Beach Week")["created"] == "2025-07-04T13:22:10Z"

    def test_repointing_with_no_manifest_folder_is_a_no_op(self, tmp_path):
        step._repoint_all(str(tmp_path / "missing"), "Beach Week", "Beach Week 2025")  # noqa: SLF001


class TestRenameKeepsOwnership:
    def test_written_paths_follow_a_renamed_folder(self, env):
        beach = _beach()
        service = FakeSharedStreams([beach])
        env.cycle(service)
        beach.name = "Beach Week 2025"
        env.cycle(service)
        assert env.state().written == {
            "Shared Albums/Beach Week 2025/IMG_8812.JPG",
            "Shared Albums/Beach Week 2025/IMG_8813.JPG",
        }

    def test_the_new_paths_are_saved_with_the_move_itself(self, env):
        beach = _beach()
        service = FakeSharedStreams([beach])
        env.cycle(service)
        beach.name = "Beach Week 2025"
        beach.ctag = "t2"
        with patch("src.shared_albums.step.download", side_effect=RuntimeError("crash")), pytest.raises(RuntimeError):
            env.cycle(service)
        assert all(path.startswith("Shared Albums/Beach Week 2025/") for path in env.state().written)


class TestRenameCrashWindow:
    def test_state_is_saved_as_soon_as_the_folder_moves(self, env):
        beach = _beach()
        service = FakeSharedStreams([beach])
        env.cycle(service)
        beach.name = "Beach Week 2025"
        beach.ctag = "t2"
        with patch("src.shared_albums.step.download", side_effect=RuntimeError("crash")), pytest.raises(RuntimeError):
            env.cycle(service)
        assert os.path.isdir(env.path("Shared Albums", "Beach Week 2025"))
        assert env.state().albums["A1"].folder == "Beach Week 2025"

    def test_a_move_whose_state_was_never_saved_is_picked_up_next_cycle(self, env):
        beach = _beach()
        service = FakeSharedStreams([beach])
        env.cycle(service)
        # The crash: folder and manifest moved, state still says the old name.
        os.rename(env.path("Shared Albums", "Beach Week"), env.path("Shared Albums", "Beach Week 2025"))
        os.rename(os.path.join(env.root, "Beach Week.json"), os.path.join(env.root, "Beach Week 2025.json"))
        beach.name = "Beach Week 2025"
        env.cycle(service)
        assert env.state().albums["A1"].folder == "Beach Week 2025"
        assert env.manifest("Beach Week 2025")["items"][0]["file"] == "Shared Albums/Beach Week 2025/IMG_8812.JPG"


class TestLivePhotosKeepTheirVideo:
    LIVE = {"size": 40, "type": "com.apple.quicktime-movie"}

    def test_a_relist_keeps_live_video_and_another_album_carries_it(self, env):
        beach = FakeSharedAlbum("A1", "Beach Week", assets=[FakeAsset("S1", live_video=self.LIVE)])
        hike = FakeSharedAlbum("A2", "Hike", ctag="t5", assets=[FakeAsset("S9", live_video=self.LIVE)])
        service = FakeSharedStreams([beach, hike])
        env.cycle(service)
        video = "Shared Albums/Beach Week/IMG_8812.MOV"
        assert env.manifest("Beach Week")["items"][0]["live_video"] == video
        assert env.manifest("Hike")["items"][0]["live_video"] == video

        beach.ctag = "t2"
        hike.ctag = "t6"
        result = env.cycle(service)

        assert result.new == 0
        assert env.manifest("Beach Week")["items"][0]["live_video"] == video
        assert env.manifest("Hike")["items"][0]["live_video"] == video

    def test_a_deleted_video_is_fetched_again_and_the_still_is_kept(self, env):
        beach = FakeSharedAlbum("A1", "Beach Week", assets=[FakeAsset("S1", live_video=self.LIVE)])
        service = FakeSharedStreams([beach])
        env.cycle(service)
        os.remove(env.path("Shared Albums", "Beach Week", "IMG_8812.MOV"))
        beach.ctag = "t2"
        env.cycle(service)
        assert os.path.exists(env.path("Shared Albums", "Beach Week", "IMG_8812.MOV"))
        assert env.manifest("Beach Week")["items"][0]["live_video"] == "Shared Albums/Beach Week/IMG_8812.MOV"
