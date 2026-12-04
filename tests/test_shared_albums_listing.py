"""Tests for listing only the Shared Albums that changed."""

import types

import pytest

from src.shared_albums.listing import list_changes, needs_listing
from src.shared_albums.state import SharedAlbumsState
from tests.shared_albums_fakes import FakeSharedAlbum, album_state


def FakeAlbum(guid, name="Beach Week", ctag="t1", assets=("a1", "a2"), error=None):  # noqa: N802 - reads as a class
    return FakeSharedAlbum(guid, name, ctag, assets, error=error)


class FakeService:
    def __init__(self, albums, changed_ids=(), rootctag="r2", error=None, incremental=False):
        self.albums = albums
        self.changed_ids = set(changed_ids)
        self.rootctag = rootctag
        self.error = error
        self.incremental = incremental
        self.asked = []
        self.viewed = None

    def changes(self, rootctag=None):
        self.asked.append(rootctag)
        if self.error:
            raise self.error
        # With a cursor Apple may list only the albums that moved; the list must come from a full call.
        albums = [a for a in self.albums if a.guid in self.changed_ids] if self.incremental and rootctag else self.albums
        return types.SimpleNamespace(albums=albums, rootctag=self.rootctag, changed_ids=self.changed_ids)

    def views(self, albums):
        self.viewed = list(albums)


def _known(guid, name="Beach Week", ctag="t1", removed=None):
    return album_state(guid, name, ctag=ctag, removed=removed)


def _state(*albums, rootctag="r1"):
    state = SharedAlbumsState(path="unused", rootctag=rootctag)
    state.albums = {a.guid: a for a in albums}
    return state


def test_unchanged_tags_list_nothing():
    albums = [FakeAlbum("A1"), FakeAlbum("A2", name="Hike")]
    service = FakeService(albums)
    listing = list_changes(service, _state(_known("A1"), _known("A2", "Hike")), set())
    assert listing.pending == []
    assert [a.guid for a in listing.seen] == ["A1", "A2"]
    assert all(a.listed == 0 for a in albums)
    assert service.asked == [None, "r1"]
    assert service.viewed == albums
    assert listing.rootctag == "r2"


def test_changed_tag_relists_that_album_only():
    unchanged, changed = FakeAlbum("A1"), FakeAlbum("A2", name="Hike", ctag="t9")
    listing = list_changes(FakeService([unchanged, changed]), _state(_known("A1"), _known("A2", "Hike")), set())
    assert [a.guid for a in listing.pending] == ["A2"]
    assert listing.assets(changed) == ["a1", "a2"]
    assert unchanged.listed == 0


def test_new_album_is_listed():
    listing = list_changes(FakeService([FakeAlbum("A1")]), _state(), set())
    assert [a.guid for a in listing.pending] == ["A1"]


def test_unreadable_tag_relists():
    listing = list_changes(FakeService([FakeAlbum("A1", ctag=None)]), _state(_known("A1")), set())
    assert [a.guid for a in listing.pending] == ["A1"]


def test_album_without_a_saved_tag_relists():
    listing = list_changes(FakeService([FakeAlbum("A1")]), _state(_known("A1", ctag=None)), set())
    assert [a.guid for a in listing.pending] == ["A1"]


def test_album_apple_names_as_changed_relists_even_with_the_same_tag():
    listing = list_changes(FakeService([FakeAlbum("A1")], changed_ids={"A1"}), _state(_known("A1")), set())
    assert [a.guid for a in listing.pending] == ["A1"]


def test_album_that_came_back_relists():
    listing = list_changes(FakeService([FakeAlbum("A1")]), _state(_known("A1", removed="2026-12-05")), set())
    assert [a.guid for a in listing.pending] == ["A1"]


def test_page_error_marks_failed_and_keeps_old_tag():
    # Timeout on a later page: the album is unchanged this cycle and its tag is not saved.
    broken = FakeAlbum("A1", ctag="t9", error=TimeoutError("page 3"))
    fine = FakeAlbum("A2", name="Hike", ctag="t9")
    state = _state(_known("A1"), _known("A2", "Hike"))
    listing = list_changes(FakeService([broken, fine]), state, set())
    assert [a.guid for a in listing.pending] == ["A1", "A2"]
    assert listing.assets(broken) is None, "a half-read listing is never used"
    assert listing.failed == {"A1"}
    assert listing.assets(fine) == ["a1", "a2"]
    assert state.albums["A1"].ctag == "t1"
    assert [a.guid for a in listing.seen] == ["A1", "A2"]
    # The next cycle, with the same tags, tries the broken one again.
    assert needs_listing(broken, state, set())


def test_album_missing_from_changes_is_gone():
    state = _state(_known("A1"), _known("A2", "Hike"), _known("A3", "Old", removed="2026-11-01"))
    listing = list_changes(FakeService([FakeAlbum("A1")]), state, set())
    assert listing.gone == {"A2"}, "an album already marked removed is not reported again"


def test_excluded_album_neither_listed_nor_gone():
    skipped = FakeAlbum("A1", name="Work offsite", ctag="t9")
    state = _state(_known("A1", "Work offsite"), _known("A2", "Work offsite 2"))
    listing = list_changes(FakeService([skipped]), state, {"Work offsite", "Work offsite 2"})
    assert listing.seen == []
    assert listing.pending == []
    assert listing.gone == set()


def test_exclude_compares_names_as_nfc():
    album = FakeAlbum("A1", name="Café night")
    listing = list_changes(FakeService([album]), _state(), {"Café night"})
    assert listing.seen == []


def test_album_without_a_name_is_skipped_this_cycle_and_not_gone():
    nameless = FakeAlbum("A1", name=None, ctag="t9")
    state = _state(_known("A1"))
    listing = list_changes(FakeService([nameless]), state, {"Beach Week"})
    assert listing.seen == []
    assert listing.pending == []
    assert listing.gone == set(), "an album that is only unnamed has not disappeared"
    assert nameless.listed == 0


def test_the_album_list_always_comes_from_a_full_call():
    # An incremental answer lists only the moved albums; the others must not look gone.
    albums = [FakeAlbum("A1"), FakeAlbum("A2", name="Hike")]
    service = FakeService(albums, changed_ids={"A2"}, incremental=True)
    listing = list_changes(service, _state(_known("A1"), _known("A2", "Hike")), set())
    assert [a.guid for a in listing.seen] == ["A1", "A2"]
    assert listing.gone == set()
    assert [a.guid for a in listing.pending] == ["A2"], "the cursor call still says which moved"
    assert service.asked == [None, "r1"]


def test_without_a_cursor_the_tags_decide_alone():
    """The full call names every album as changed; trusting that re-listed every album, every cycle,
    whenever the cursor had not been saved (any failing file holds it back)."""
    albums = [FakeAlbum("A1"), FakeAlbum("A2", name="Hike", ctag="t9")]
    service = FakeService(albums, changed_ids={"A1", "A2"})
    listing = list_changes(service, _state(_known("A1"), _known("A2", "Hike"), rootctag=None), set())
    assert [a.guid for a in listing.pending] == ["A2"]


def test_without_a_cursor_one_full_call_is_enough():
    service = FakeService([FakeAlbum("A1")])
    list_changes(service, _state(rootctag=None), set())
    assert service.asked == [None]


@pytest.mark.parametrize("fails", ["changes", "views"])
def test_getchanges_error_raises_and_changes_nothing(fails):
    albums = [FakeAlbum("A1", ctag="t9")]
    service = FakeService(albums, error=OSError("down") if fails == "changes" else None)
    if fails == "views":
        service.views = lambda _albums: (_ for _ in ()).throw(OSError("down"))
    state = _state(_known("A1"))
    with pytest.raises(OSError):
        list_changes(service, state, set())
    assert albums[0].listed == 0
    assert state.albums["A1"].ctag == "t1"
    assert state.rootctag == "r1"
