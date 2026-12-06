"""Tests for downloading a shared album plan."""

import os
from datetime import timedelta
from unittest.mock import patch

import pytest

from src.shared_albums.download import download
from src.shared_albums.plan import Download, Plan
from tests.shared_albums_fakes import ADDED, TAKEN, FakeAsset


def _plan(*downloads):
    return Plan(downloads=list(downloads))


def test_downloads_into_the_album_folder_and_stamps_the_capture_time(tmp_path):
    asset = FakeAsset("S1")
    result = download(
        _plan(Download(asset, "Shared Albums/Beach Week/IMG_8812.JPG", "original", TAKEN, 1000)),
        str(tmp_path),
    )
    path = tmp_path / "Shared Albums" / "Beach Week" / "IMG_8812.JPG"
    assert (result.ok, result.failed) == (1, [])
    assert path.read_bytes() == b"x" * 1000
    assert os.stat(path).st_mtime == TAKEN.timestamp()
    assert [p.name for p in path.parent.iterdir()] == ["IMG_8812.JPG"], "no .part file left"
    assert asset.requests[0][0] == "original"
    assert asset.requests[0][1]["timeout"] > 0


def test_mtime_falls_back_to_the_date_added_and_then_to_now(tmp_path):
    first = Download(FakeAsset("S1"), "a/one.JPG", "original", ADDED, 1000)
    second = Download(FakeAsset("S2", added_date=None), "a/two.JPG", "original", None, 1000)
    download(_plan(first, second), str(tmp_path))
    assert os.stat(tmp_path / "a" / "one.JPG").st_mtime == ADDED.timestamp()
    assert os.stat(tmp_path / "a" / "two.JPG").st_mtime > (ADDED + timedelta(days=30)).timestamp()


def test_live_photo_video_is_fetched_by_its_own_version(tmp_path):
    live = {"size": 40, "type": "com.apple.quicktime-movie"}
    asset = FakeAsset("S1", live_video=live)
    result = download(
        _plan(
            Download(asset, "Shared Albums/Beach Week/IMG_8812.JPG", "original", TAKEN, 1000),
            Download(asset, "Shared Albums/Beach Week/IMG_8812.MOV", "live_video", TAKEN, 40),
        ),
        str(tmp_path),
    )
    assert result.ok == 2
    assert (tmp_path / "Shared Albums" / "Beach Week" / "IMG_8812.MOV").read_bytes() == b"x" * 40
    assert [v for v, _ in asset.requests] == ["original", "live_video"]


def test_a_short_body_fails_and_leaves_no_file(tmp_path):
    asset = FakeAsset("S1", body=b"short", content_length=1000)
    result = download(
        _plan(Download(asset, "Shared Albums/Beach Week/IMG_8812.JPG", "original", TAKEN, 1000)),
        str(tmp_path),
    )
    assert result.ok == 0
    assert [d.rel_path for d in result.failed] == ["Shared Albums/Beach Week/IMG_8812.JPG"]
    assert list((tmp_path / "Shared Albums" / "Beach Week").iterdir()) == []


def test_an_error_fails_that_file_and_the_rest_still_download(tmp_path):
    def boom(version):
        msg = "reset"
        raise ConnectionError(msg)

    bad = FakeAsset("S1", body=boom)
    good = FakeAsset("S2", fingerprint="b")
    result = download(
        _plan(
            Download(bad, "a/bad.JPG", "original", TAKEN, 1000),
            Download(good, "a/good.JPG", "original", TAKEN, 1000),
        ),
        str(tmp_path),
    )
    assert (result.ok, [d.rel_path for d in result.failed]) == (1, ["a/bad.JPG"])
    assert (tmp_path / "a" / "good.JPG").exists()
    assert not (tmp_path / "a" / "bad.JPG").exists()


def test_a_folder_that_cannot_be_made_is_a_failed_download(tmp_path):
    (tmp_path / "blocked").write_bytes(b"a file, not a folder")
    result = download(_plan(Download(FakeAsset("S1"), "blocked/IMG_8812.JPG", "original", TAKEN, 1000)), str(tmp_path))
    assert result.ok == 0
    assert len(result.failed) == 1


@pytest.mark.parametrize("threads", [1, 3])
def test_many_files(tmp_path, threads):
    downloads = [
        Download(FakeAsset(f"S{n}", size=10 + n), f"Shared Albums/Beach Week/{n}.JPG", "original", TAKEN, 10 + n)
        for n in range(6)
    ]
    result = download(_plan(*downloads), str(tmp_path), max_threads=threads)
    assert result.ok == 6
    assert sorted(p.stat().st_size for p in (tmp_path / "Shared Albums" / "Beach Week").iterdir()) == [
        10 + n for n in range(6)
    ]


def test_nothing_to_download(tmp_path):
    result = download(_plan(), str(tmp_path))
    assert (result.ok, result.failed) == (0, [])
    assert list(tmp_path.iterdir()) == []


def test_failed_downloads_say_why(tmp_path):
    def boom(version):
        msg = "reset"
        raise ConnectionError(msg)

    no_original = FakeAsset("S2", fingerprint="b")
    del no_original.versions["original"]
    short = FakeAsset("S3", fingerprint="c", body=b"short", content_length=1000)
    result = download(
        _plan(
            Download(FakeAsset("S1", body=boom), "a/boom.JPG", "original", TAKEN, 1000),
            Download(no_original, "a/none.JPG", "original", TAKEN, 1000),
            Download(short, "a/short.JPG", "original", TAKEN, 1000),
        ),
        str(tmp_path),
    )
    assert result.reasons == {
        "a/boom.JPG": "download_error",
        "a/none.JPG": "not offered by Apple",
        "a/short.JPG": "size_mismatch",
    }


def test_an_error_outside_the_downloader_is_a_download_error(tmp_path):
    asset = FakeAsset("S1")
    with patch("src.shared_albums.download.download_photo_from_server", side_effect=RuntimeError("boom")):
        result = download(_plan(Download(asset, "a/x.JPG", "original", TAKEN, 1000)), str(tmp_path))
    assert result.reasons == {"a/x.JPG": "download_error"}
