"""Tests for the visual check of unsure Shared Album matches."""

import io
import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from PIL import Image, ImageDraw

from src.shared_albums import looks_same
from src.shared_albums.photo_index import Entry
from src.shared_albums.state import SharedAlbumsState
from tests.shared_albums_fakes import FakeAsset


def _jpeg(picture, size=None):
    if size:
        picture = picture.resize(size)
    buffer = io.BytesIO()
    picture.save(buffer, format="JPEG", quality=85)
    return buffer.getvalue()


def _beach():
    """Sky, sea and a sun: plenty of horizontal structure."""
    picture = Image.new("L", (160, 120), 200)
    draw = ImageDraw.Draw(picture)
    draw.rectangle((0, 60, 160, 120), fill=60)
    draw.ellipse((100, 10, 140, 50), fill=250)
    draw.polygon([(0, 120), (50, 70), (90, 120)], fill=20)
    return picture


def _mountains():
    """Something else entirely: the same canvas, a different arrangement."""
    picture = Image.new("L", (160, 120), 30)
    draw = ImageDraw.Draw(picture)
    draw.rectangle((0, 0, 70, 120), fill=220)
    draw.ellipse((10, 80, 70, 115), fill=90)
    draw.polygon([(160, 0), (100, 50), (160, 100)], fill=200)
    return picture


class TestDhash:
    def test_it_is_64_bits(self):
        assert 0 < looks_same.dhash(_jpeg(_beach())) < 2**64

    def test_identical_images_same(self):
        data = _jpeg(_beach())
        assert looks_same.distance(data, data) == 0
        assert looks_same.looks_same(data, data)

    def test_resized_copy_same(self):
        assert looks_same.looks_same(_jpeg(_beach()), _jpeg(_beach(), size=(80, 60)))
        assert looks_same.looks_same(_jpeg(_beach(), size=(1600, 1200)), _jpeg(_beach(), size=(320, 240)))

    def test_different_images_differ(self):
        assert not looks_same.looks_same(_jpeg(_beach()), _jpeg(_mountains()))
        assert looks_same.distance(_jpeg(_beach()), _jpeg(_mountains())) > looks_same.MAX_DISTANCE

    def test_the_threshold_is_four_bits(self):
        assert looks_same.MAX_DISTANCE == 4
        with patch.object(looks_same, "dhash", side_effect=[0b1111, 0b0000_0000_0001]):
            assert looks_same.looks_same(b"a", b"b") is True  # three bits apart
        with patch.object(looks_same, "dhash", side_effect=[0b11111, 0b100000]):
            assert looks_same.looks_same(b"a", b"b") is False  # six bits apart

    def test_flat_pictures_never_match_each_other(self):
        grey = _jpeg(Image.new("L", (40, 40), 128))
        white = _jpeg(Image.new("L", (40, 40), 255))
        assert looks_same.distance(grey, white) == looks_same.HASH_BITS
        assert not looks_same.looks_same(grey, grey)

    def test_something_that_is_not_an_image_cannot_be_compared(self):
        assert looks_same.distance(b"<html>an error page</html>", _jpeg(_beach())) is None
        assert not looks_same.looks_same(b"junk", b"junk")

    def test_a_decompression_bomb_cannot_be_compared(self):
        with patch.object(looks_same, "dhash", side_effect=Image.DecompressionBombError("huge")):
            assert looks_same.distance(b"a", b"b") is None


class TestWithoutPillow:
    def test_without_pillow_unsure_is_different(self):
        with patch.object(looks_same, "Image", None):
            assert looks_same.available() is False
            assert looks_same.distance(b"a", b"b") is None
            assert looks_same.looks_same(_jpeg(_beach()), _jpeg(_beach())) is False
            with pytest.raises(RuntimeError):
                looks_same.dhash(b"a")

    def test_without_pillow_nothing_is_fetched_or_stored(self):
        state = SharedAlbumsState(path="unused")
        service = FakeSession({})
        with patch.object(looks_same, "Image", None):
            assert looks_same.check_pairs([(FakeAsset("S1"), _entry())], state, _api(service), service) == 0
        assert state.pairs == {}
        assert service.session.gets == []

    def test_with_pillow_it_is_available(self):
        assert looks_same.available() is True


class FakeSession:
    """A shared streams service and a photos service in one, serving thumbnails by URL."""

    def __init__(self, thumbnails, lookup=None, post_ok=True):
        self.thumbnails = thumbnails
        self.lookup = lookup
        self.post_ok = post_ok
        self.gets = []
        self.posts = []
        self.session = self

    def get(self, url, timeout=None):
        self.gets.append(url)
        found = self.thumbnails.get(url)
        if isinstance(found, Exception):
            raise found
        return SimpleNamespace(ok=found is not None, content=found)

    def post(self, url, data=None, headers=None, timeout=None):
        self.posts.append((url, json.loads(data), headers, timeout))
        body = {
            "records": [
                {
                    "recordName": "L1",
                    "fields": {"resJPEGThumbRes": {"value": {"downloadURL": "https://lib.invalid/L1"}}},
                },
            ],
        }
        return SimpleNamespace(ok=self.post_ok, json=lambda: self.lookup if self.lookup is not None else body)


def _entry(asset_id="L1", library="PrimarySync"):
    return Entry(library, "Sam/IMG_1.HEIC", 1, "IMG_1", "photo", None, 100, "original", asset_id)


def _api(photos_service):
    library = SimpleNamespace(
        service=SimpleNamespace(
            _service_endpoint="https://photos.invalid/db",
            params={"dsid": "1"},
            session=photos_service.session,
        ),
        zone_id={"zoneName": "PrimarySync"},
    )
    return SimpleNamespace(photos=SimpleNamespace(libraries={"PrimarySync": library}))


class TestThumbnails:
    def test_the_album_side_uses_the_shared_streams_session(self):
        service = FakeSession({"https://thumbs.invalid/S1": b"jpeg"})
        assert looks_same.album_thumbnail(service, FakeAsset("S1"), 30) == b"jpeg"

    def test_an_album_photo_without_a_thumbnail_or_a_failed_fetch_gives_none(self):
        service = FakeSession({})
        assert looks_same.album_thumbnail(service, FakeAsset("S1", thumbnail_url=None), 30) is None
        assert looks_same.album_thumbnail(service, FakeAsset("S1"), 30) is None

    def test_the_library_side_looks_the_record_up_then_fetches_the_thumbnail(self):
        photos = FakeSession({"https://lib.invalid/L1": b"jpeg"})
        assert looks_same.library_thumbnail(_api(photos), "PrimarySync", "L1", 30) == b"jpeg"
        url, body, headers, timeout = photos.posts[0]
        assert url.startswith("https://photos.invalid/db/records/lookup?")
        assert body == {
            "records": [{"recordName": "L1"}],
            "desiredKeys": ["resJPEGThumbRes"],
            "zoneID": {"zoneName": "PrimarySync"},
        }
        assert (headers, timeout) == ({"Content-type": "text/plain"}, 30)
        assert photos.gets == ["https://lib.invalid/L1"]

    @pytest.mark.parametrize(
        "lookup",
        [
            {"records": []},
            {},
            {"records": [{"recordName": "L1", "serverErrorCode": "NOT_FOUND"}]},
            {"records": [{"fields": {"resJPEGThumbRes": {"value": {}}}}]},
        ],
    )
    def test_a_record_without_a_thumbnail_gives_none(self, lookup):
        photos = FakeSession({}, lookup=lookup)
        assert looks_same.library_thumbnail(_api(photos), "PrimarySync", "L1", 30) is None
        assert photos.gets == []

    def test_a_failed_lookup_or_fetch_gives_none(self):
        assert looks_same.library_thumbnail(_api(FakeSession({}, post_ok=False)), "PrimarySync", "L1", 30) is None
        assert looks_same.library_thumbnail(_api(FakeSession({})), "PrimarySync", "L1", 30) is None


class TestCheckPairs:
    def _setup(self, album_image, library_image, **kwargs):
        service = FakeSession({"https://thumbs.invalid/S1": album_image, "https://lib.invalid/L1": library_image})
        return service, _api(service), SharedAlbumsState(path="unused")

    def test_a_pair_that_looks_the_same_is_remembered_as_true(self):
        service, api, state = self._setup(_jpeg(_beach()), _jpeg(_beach(), size=(80, 60)))
        assert looks_same.check_pairs([(FakeAsset("S1"), _entry())], state, api, service) == 1
        assert state.pairs == {"S1|L1": True}

    def test_a_pair_that_does_not_is_remembered_as_false(self):
        service, api, state = self._setup(_jpeg(_beach()), _jpeg(_mountains()))
        looks_same.check_pairs([(FakeAsset("S1"), _entry())], state, api, service)
        assert state.pairs == {"S1|L1": False}

    def test_pair_checked_once(self):
        service, api, state = self._setup(_jpeg(_beach()), _jpeg(_beach()))
        pair = [(FakeAsset("S1"), _entry())]
        looks_same.check_pairs(pair, state, api, service)
        fetched = len(service.gets)
        assert looks_same.check_pairs(pair, state, api, service) == 0
        assert len(service.gets) == fetched

    def test_at_most_the_limit_of_new_pairs_per_cycle(self):
        service = FakeSession({"https://lib.invalid/L1": _jpeg(_beach())})
        for n in range(5):
            service.thumbnails[f"https://thumbs.invalid/S{n}"] = _jpeg(_beach())
        api, state = _api(service), SharedAlbumsState(path="unused")
        pairs = [(FakeAsset(f"S{n}"), _entry(asset_id=f"L{n}")) for n in range(5)]
        assert looks_same.check_pairs(pairs, state, api, service, limit=2) == 2
        assert len(state.pairs) == 2
        looks_same.check_pairs(pairs, state, api, service, limit=2)
        assert len(state.pairs) == 4, "the next cycle takes the next ones, the settled ones are skipped"

    def test_the_default_limit_is_two_hundred(self):
        assert looks_same.MAX_NEW_PAIRS == 200

    @pytest.mark.parametrize(
        "thumbnails",
        [
            {},  # nothing to fetch
            {"https://thumbs.invalid/S1": b"<html>error</html>", "https://lib.invalid/L1": b"<html>error</html>"},
            {"https://thumbs.invalid/S1": ConnectionError("reset"), "https://lib.invalid/L1": b"x"},
        ],
    )
    def test_a_pair_that_cannot_be_read_is_not_remembered_so_it_is_tried_again(self, thumbnails):
        service = FakeSession(thumbnails)
        state = SharedAlbumsState(path="unused")
        assert looks_same.check_pairs([(FakeAsset("S1"), _entry())], state, _api(service), service) == 0
        assert state.pairs == {}

    def test_a_library_entry_without_an_asset_id_is_skipped(self):
        service, api, state = self._setup(_jpeg(_beach()), _jpeg(_beach()))
        assert looks_same.check_pairs([(FakeAsset("S1"), _entry(asset_id=""))], state, api, service) == 0
        assert service.gets == []

    def test_a_library_that_is_not_listed_is_tried_again_later(self):
        service, api, state = self._setup(_jpeg(_beach()), _jpeg(_beach()))
        assert looks_same.check_pairs([(FakeAsset("S1"), _entry(library="SharedSync-1"))], state, api, service) == 0
        assert state.pairs == {}

    def test_logs_counts_only(self, caplog):
        service, api, state = self._setup(_jpeg(_beach()), _jpeg(_beach()))
        looks_same.check_pairs([(FakeAsset("S1"), _entry())], state, api, service)
        assert "looked at 1 unsure photo pairs, 1 settled, 0 to try again" in caplog.text
        for secret in ("thumbs.invalid", "lib.invalid", "records/lookup", "IMG_1"):
            assert secret not in caplog.text


def test_the_module_imports_and_reports_itself_unavailable_when_pillow_is_not_installed():
    import importlib
    import sys

    try:
        with patch.dict(sys.modules, {"PIL": None}):
            reloaded = importlib.reload(looks_same)
            assert reloaded.Image is None
            assert reloaded.available() is False
    finally:
        importlib.reload(looks_same)
    assert looks_same.available() is True
