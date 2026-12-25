"""Tests for Shared Albums state and folder names."""

import json
import os
import stat
import types
from unittest.mock import patch

import pytest

from src.shared_albums import atomic_write
from src.shared_albums.state import (
    FALLBACK_FOLDER_NAME,
    SharedAlbumsState,
    assign_folder,
    clean_file_name,
    clean_folder_name,
    recover_albums,
    rename_on_disk,
)
from tests.shared_albums_fakes import album_state


def _album(guid="A1", name="Beach Week", owner="Sam"):
    return types.SimpleNamespace(guid=guid, name=name, owner_first_name=owner)


def _known(guid, name, folder, owner="Sam", removed=None):
    return album_state(guid, name, folder=folder, owner=owner, created="2024-06-30T19:04:00Z", removed=removed)


def _state(*albums):
    state = SharedAlbumsState(path="unused")
    state.albums = {a.guid: a for a in albums}
    return state


class TestAssignFolder:
    def test_new_album_gets_its_name(self):
        assert assign_folder(_state(), _album()) == "Beach Week"

    def test_same_name_gets_owner_suffix(self):
        state = _state(_known("A1", "Beach Week", "Beach Week", owner="Sam"))
        assert assign_folder(state, _album("A2", "Beach Week", owner="Alex")) == "Beach Week (Alex)"

    def test_same_name_same_owner_gets_number(self):
        state = _state(
            _known("A1", "Beach Week", "Beach Week"),
            _known("A2", "Beach Week", "Beach Week (Sam)"),
        )
        assert assign_folder(state, _album("A3", "Beach Week", owner="Sam")) == "Beach Week (Sam) (2)"
        state.albums["A3"] = _known("A3", "Beach Week", "Beach Week (Sam) (2)")
        assert assign_folder(state, _album("A4", "Beach Week", owner="Sam")) == "Beach Week (Sam) (3)"

    def test_unknown_owner_gets_number_directly(self):
        state = _state(_known("A1", "Beach Week", "Beach Week"))
        assert assign_folder(state, _album("A2", "Beach Week", owner=None)) == "Beach Week (2)"

    def test_clash_ignores_case(self):
        state = _state(_known("A1", "beach week", "beach week"))
        assert assign_folder(state, _album("A2", "Beach Week", owner="Alex")) == "Beach Week (Alex)"

    def test_folder_of_a_removed_album_stays_reserved(self):
        state = _state(_known("A1", "Beach Week", "Beach Week", removed="2026-12-05"))
        assert assign_folder(state, _album("A2", "Beach Week", owner="Alex")) == "Beach Week (Alex)"

    def test_known_album_keeps_its_folder(self):
        state = _state(_known("A1", "Beach Week", "Beach Week (Sam)"))
        assert assign_folder(state, _album("A1", "Beach Week")) == "Beach Week (Sam)"

    def test_renamed_album_gets_a_new_folder(self):
        state = _state(_known("A1", "Beach Week", "Beach Week"))
        assert assign_folder(state, _album("A1", "Beach Week 2025")) == "Beach Week 2025"

    def test_rename_to_its_own_cleaned_folder_does_not_clash_with_itself(self):
        state = _state(_known("A1", "Beach: Week", "Beach_ Week"))
        assert assign_folder(state, _album("A1", "Beach/ Week")) == "Beach_ Week"

    def test_rename_onto_another_albums_folder_is_suffixed(self):
        state = _state(_known("A1", "Beach Week", "Beach Week"), _known("A2", "Hike", "Hike"))
        assert assign_folder(state, _album("A2", "Beach Week", owner="Alex")) == "Beach Week (Alex)"

    def test_album_named_like_another_albums_manifest_is_kept_apart(self):
        # "Foo.json" as a folder would sit where album "Foo"'s manifest goes.
        state = _state(_known("A1", "Foo", "Foo"))
        assert assign_folder(state, _album("A2", "Foo.json", owner="Alex")) == "Foo.json (Alex)"

    def test_album_whose_manifest_would_land_on_another_albums_folder_is_kept_apart(self):
        # Album "Foo" would write Foo.json, which is the folder of the album "Foo.json".
        state = _state(_known("A1", "Foo.json", "Foo.json"))
        assert assign_folder(state, _album("A2", "Foo", owner="Alex")) == "Foo (Alex)"

    def test_numbered_candidates_also_avoid_manifest_names(self):
        state = _state(
            _known("A1", "Foo", "Foo"),
            _known("A2", "Foo", "Foo (Sam)"),
            _known("A3", "x", "Foo (Sam) (2).json"),
        )
        assert assign_folder(state, _album("A4", "Foo", owner="Sam")) == "Foo (Sam) (3)"

    def test_assign_does_not_change_state(self):
        state = _state()
        assign_folder(state, _album())
        assert state.albums == {}


class TestCleanFolderName:
    @pytest.mark.parametrize(
        ("raw", "clean"),
        [
            ("Grandma's 90th", "Grandma's 90th"),
            ("Beach/Week", "Beach_Week"),
            ('A:B*C?D"E<F>G|H\\I', "A_B_C_D_E_F_G_H_I"),
            ("  spaced   out  ", "spaced out"),
            ("trailing dots...", "trailing dots"),
            ("tab\tand\x00nul", "tab_and_nul"),
            ("Café", "Café"),
            ("..", FALLBACK_FOLDER_NAME),
            ("", FALLBACK_FOLDER_NAME),
            (None, FALLBACK_FOLDER_NAME),
        ],
    )
    def test_unsafe_characters_cleaned(self, raw, clean):
        assert clean_folder_name(raw) == clean

    def test_long_names_are_cut(self):
        assert len(clean_folder_name("x" * 500)) == 120


class TestRenameOnDisk:
    def test_rename_moves_folder_and_manifest(self, tmp_path):
        (tmp_path / "Beach Week").mkdir()
        (tmp_path / "Beach Week" / "IMG_1.JPG").write_bytes(b"x")
        (tmp_path / "Beach Week.json").write_text("{}")
        assert rename_on_disk(str(tmp_path), "Beach Week", "Beach Week 2025") is True
        assert (tmp_path / "Beach Week 2025" / "IMG_1.JPG").read_bytes() == b"x"
        assert (tmp_path / "Beach Week 2025.json").read_text() == "{}"
        assert not (tmp_path / "Beach Week").exists()
        assert not (tmp_path / "Beach Week.json").exists()

    def test_rename_refuses_existing_target(self, tmp_path):
        (tmp_path / "Beach Week").mkdir()
        (tmp_path / "Beach Week.json").write_text("{}")
        (tmp_path / "Other").mkdir()
        assert rename_on_disk(str(tmp_path), "Beach Week", "Other") is False
        assert (tmp_path / "Beach Week").is_dir()
        assert (tmp_path / "Beach Week.json").exists()

    def test_rename_refuses_existing_target_manifest(self, tmp_path):
        (tmp_path / "Beach Week").mkdir()
        (tmp_path / "Other.json").write_text("{}")
        assert rename_on_disk(str(tmp_path), "Beach Week", "Other") is False
        assert (tmp_path / "Beach Week").is_dir()

    def test_same_name_is_a_no_op(self, tmp_path):
        assert rename_on_disk(str(tmp_path), "Beach Week", "Beach Week") is True

    def test_nothing_on_disk_is_fine(self, tmp_path):
        assert rename_on_disk(str(tmp_path), "Beach Week", "Beach Week 2025") is True

    def test_manifest_only_is_moved(self, tmp_path):
        (tmp_path / "Beach Week.json").write_text("{}")
        assert rename_on_disk(str(tmp_path), "Beach Week", "New") is True
        assert (tmp_path / "New.json").exists()

    def test_a_folder_named_like_the_manifest_is_not_moved_as_one(self, tmp_path):
        # Album "Foo.json" has a folder called "Foo.json"; renaming album "Foo" must leave it be.
        (tmp_path / "Foo").mkdir()
        (tmp_path / "Foo.json").mkdir()
        (tmp_path / "Foo.json" / "IMG_1.JPG").write_bytes(b"x")
        assert rename_on_disk(str(tmp_path), "Foo", "Bar") is True
        assert (tmp_path / "Bar").is_dir()
        assert (tmp_path / "Foo.json" / "IMG_1.JPG").read_bytes() == b"x"
        assert not (tmp_path / "Bar.json").exists()

    def test_a_manifest_that_is_a_link_is_not_moved(self, tmp_path):
        (tmp_path / "elsewhere.json").write_text("{}")
        (tmp_path / "Foo.json").symlink_to(tmp_path / "elsewhere.json")
        assert rename_on_disk(str(tmp_path), "Foo", "Bar") is True
        assert (tmp_path / "Foo.json").is_symlink()
        assert not (tmp_path / "Bar.json").exists()

    def test_failed_rollback_is_logged_not_raised(self, tmp_path, caplog):
        (tmp_path / "Beach Week").mkdir()
        (tmp_path / "Beach Week.json").write_text("{}")

        def always_fail_after_first(source, target):
            if str(source).endswith(".json") or str(source).endswith("New"):
                msg = "busy"
                raise OSError(msg)
            os.replace(source, target)

        with patch("src.shared_albums.state.os.rename", side_effect=always_fail_after_first):
            assert rename_on_disk(str(tmp_path), "Beach Week", "New") is False
        assert "Could not undo a partial" in caplog.text

    def test_failed_second_move_puts_the_folder_back(self, tmp_path):
        (tmp_path / "Beach Week").mkdir()
        (tmp_path / "Beach Week.json").write_text("{}")
        real_rename = os.rename

        def flaky(source, target):
            if str(source).endswith(".json"):
                msg = "busy"
                raise OSError(msg)
            real_rename(source, target)

        with patch("src.shared_albums.state.os.rename", side_effect=flaky):
            assert rename_on_disk(str(tmp_path), "Beach Week", "New") is False
        assert (tmp_path / "Beach Week").is_dir()
        assert not (tmp_path / "New").exists()


class TestStateFile:
    def test_state_round_trip(self, tmp_path):
        path = str(tmp_path / "shared-albums.json")
        state = SharedAlbumsState(path=path, rootctag="r1")
        state.albums["A1"] = _known("A1", "Beach Week", "Beach Week")
        state.albums["A2"] = _known("A2", "Hike", "Hike", owner=None, removed="2026-12-05")
        state.save()
        loaded = SharedAlbumsState.load(path)
        assert loaded.rootctag == "r1"
        assert loaded.albums == state.albums
        assert os.listdir(tmp_path) == ["shared-albums.json"]

    def test_missing_file_gives_empty_state(self, tmp_path):
        loaded = SharedAlbumsState.load(str(tmp_path / "shared-albums.json"))
        assert loaded.rootctag is None
        assert loaded.albums == {}

    def test_default_path_is_beside_the_other_state_files(self):
        from src.web_signals import _state_path

        assert os.path.dirname(SharedAlbumsState().path) == os.path.dirname(_state_path())
        assert SharedAlbumsState().path.endswith("shared-albums.json")

    def test_load_without_a_path_uses_the_default(self, tmp_path):
        with patch("src.shared_albums.state.state_file_path", return_value=str(tmp_path / "s.json")):
            assert SharedAlbumsState.load().path == str(tmp_path / "s.json")

    @pytest.mark.parametrize(
        "content",
        [
            "{not json",
            "[]",
            json.dumps({"version": 2, "rootctag": None, "albums": {}}),
            json.dumps({"version": 1, "rootctag": None, "albums": {"A1": {"guid": "A1"}}}),
        ],
    )
    def test_unreadable_state_is_set_aside_and_starts_empty(self, tmp_path, content, caplog):
        path = tmp_path / "shared-albums.json"
        path.write_text(content)
        loaded = SharedAlbumsState.load(str(path))
        assert loaded.albums == {}
        assert not path.exists()
        assert (tmp_path / "shared-albums.json.corrupt").read_text() == content
        assert "could not be read" in caplog.text

    def test_an_earlier_set_aside_state_is_never_overwritten(self, tmp_path):
        path = tmp_path / "shared-albums.json"
        for content in ("{first", "{second"):
            path.write_text(content)
            SharedAlbumsState.load(str(path))
        assert (tmp_path / "shared-albums.json.corrupt").read_text() == "{first"
        assert (tmp_path / "shared-albums.json.corrupt.1").read_text() == "{second"

    def test_unreadable_state_that_cannot_be_moved_still_starts_empty(self, tmp_path, caplog):
        path = tmp_path / "shared-albums.json"
        path.write_text("{not json")
        with patch("src.shared_albums.state.os.replace", side_effect=OSError("read-only")):
            assert SharedAlbumsState.load(str(path)).albums == {}
        assert "Could not set the unreadable" in caplog.text

    def test_an_io_error_is_raised_not_mistaken_for_an_empty_state(self, tmp_path):
        folder = tmp_path / "shared-albums.json"
        folder.mkdir()
        with pytest.raises(OSError):
            SharedAlbumsState.load(str(folder))

    def test_unknown_album_keys_are_ignored(self, tmp_path):
        path = tmp_path / "shared-albums.json"
        album = {
            "guid": "A1",
            "name": "Beach Week",
            "folder": "Beach Week",
            "ctag": None,
            "owner": None,
            "created": None,
            "added": "2026-12-01",
            "later": 1,
        }
        path.write_text(json.dumps({**_SECTIONS, "albums": {"A1": album}}))
        assert SharedAlbumsState.load(str(path)).albums["A1"].removed is None

    def test_failed_save_leaves_no_temp_file(self, tmp_path):
        state = SharedAlbumsState(path=str(tmp_path / "shared-albums.json"))
        with patch("src.shared_albums.state.os.replace", side_effect=OSError("disk full")), pytest.raises(OSError):
            state.save()
        assert os.listdir(tmp_path) == []


class TestRecoverFromManifests:
    def _manifest(self, root, folder, guid="A1", **fields):
        data = {
            "album": folder,
            "id": guid,
            "owner": "Sam",
            "created": "2024-06-30T19:04:00Z",
            "added": "2026-12-01",
            "removed": None,
            "items": [],
        }
        data.update(fields)
        (root / f"{folder}.json").write_text(json.dumps(data))

    def test_corrupt_state_recovers_dates_from_manifests(self, tmp_path):
        root = tmp_path / "Shared Albums"
        root.mkdir()
        self._manifest(root, "Beach Week", "A1")
        self._manifest(root, "Hike", "A2", removed="2026-12-05", owner=None, created=None)
        state_path = tmp_path / "shared-albums.json"
        state_path.write_text("{not json")

        loaded = SharedAlbumsState.load(str(state_path), manifests_root=str(root))

        beach = loaded.albums["A1"]
        assert (beach.name, beach.folder, beach.owner, beach.created, beach.added, beach.removed) == (
            "Beach Week",
            "Beach Week",
            "Sam",
            "2024-06-30T19:04:00Z",
            "2026-12-01",
            None,
        )
        assert beach.ctag is None, "recovered albums are listed again"
        assert loaded.albums["A2"].removed == "2026-12-05"
        assert (tmp_path / "shared-albums.json.corrupt").exists()
        # A recovered album keeps its folder.
        assert assign_folder(loaded, _album("A1", "Beach Week")) == "Beach Week"

    def test_missing_state_also_recovers(self, tmp_path):
        root = tmp_path / "Shared Albums"
        root.mkdir()
        self._manifest(root, "Beach Week", "A1")
        assert "A1" in SharedAlbumsState.load(str(tmp_path / "shared-albums.json"), manifests_root=str(root)).albums

    def test_good_state_is_not_overridden_by_manifests(self, tmp_path):
        root = tmp_path / "Shared Albums"
        root.mkdir()
        self._manifest(root, "Beach Week", "A1")
        state = SharedAlbumsState(path=str(tmp_path / "shared-albums.json"))
        state.save()
        assert SharedAlbumsState.load(state.path, manifests_root=str(root)).albums == {}

    def test_unusable_manifests_are_skipped_and_left_alone(self, tmp_path):
        root = tmp_path / "Shared Albums"
        root.mkdir()
        (root / "bad.json").write_text("{not json")
        (root / "folder.json").mkdir()
        (root / "notes.txt").write_text("x")
        (root / "old.json.corrupt").write_text("{}")
        self._manifest(root, "No Id", "A9", id=None)
        self._manifest(root, "No Added", "A8", added=None)
        self._manifest(root, "Good", "A1")
        (root / "Dup.json").write_text((root / "Good.json").read_text())
        folder_as_manifest = root / "Dir.json"
        folder_as_manifest.mkdir()

        albums = recover_albums(str(root))

        assert list(albums) == ["A1"]
        assert albums["A1"].folder == "Dup", "the first manifest by name wins"  # Dup sorts before Good
        assert (root / "bad.json").read_text() == "{not json", "other manifests are never moved aside"

    def test_unreadable_manifest_is_skipped(self, tmp_path):
        root = tmp_path / "Shared Albums"
        root.mkdir()
        self._manifest(root, "Good", "A1")
        with patch("src.shared_albums.state.read_manifest", side_effect=OSError("denied")):
            assert recover_albums(str(root)) == {}

    def test_nothing_to_recover_without_a_folder(self, tmp_path):
        assert recover_albums(None) == {}
        assert recover_albums(str(tmp_path / "missing")) == {}


class TestCleanFileName:
    @pytest.mark.parametrize(
        ("raw", "clean"),
        [
            ("IMG_8812.JPG", "IMG_8812.JPG"),
            ("../../etc/pass:wd?.JPG", "pass_wd_.JPG"),
            ("..\\x\\y.PNG", "y.PNG"),
            ("Cafe\u0301.heic", "Caf\u00e9.heic"),
            (" .hidden.jpg ", "hidden.jpg"),
            ("..", "fallback.JPG"),
            ("", "fallback.JPG"),
            (None, "fallback.JPG"),
        ],
    )
    def test_names_are_made_safe(self, raw, clean):
        assert clean_file_name(raw, "fallback.JPG") == clean


_SECTIONS = {"version": 1, "rootctag": None, "albums": {}, "failures": {}, "written": [], "pairs": {}}


class TestRenameAlreadyDone:
    def test_old_gone_and_new_present_counts_as_done(self, tmp_path):
        # A crash after the move and before the state was saved leaves exactly this.
        (tmp_path / "New").mkdir()
        (tmp_path / "New.json").write_text("{}")
        assert rename_on_disk(str(tmp_path), "Old", "New") is True
        assert (tmp_path / "New").is_dir()

    def test_only_the_manifest_moved_counts_as_done(self, tmp_path):
        (tmp_path / "New.json").write_text("{}")
        assert rename_on_disk(str(tmp_path), "Old", "New") is True

    def test_old_still_there_beside_a_present_target_is_still_refused(self, tmp_path):
        (tmp_path / "Old").mkdir()
        (tmp_path / "New").mkdir()
        assert rename_on_disk(str(tmp_path), "Old", "New") is False


class TestFailureCounts:
    def test_counts_round_trip(self, tmp_path):
        state = SharedAlbumsState(path=str(tmp_path / "s.json"))
        state.failures = {"S2": {"count": 2, "reason": "download_error"}}
        state.save()
        assert SharedAlbumsState.load(state.path).failures == state.failures


class TestWrittenAndPairs:
    def test_round_trip(self, tmp_path):
        state = SharedAlbumsState(path=str(tmp_path / "s.json"))
        state.written = {"Shared Albums/Beach Week/b.JPG", "Shared Albums/Beach Week/a.JPG"}
        state.pairs = {"S1|L1": True, "S2|L2": False}
        state.save()
        loaded = SharedAlbumsState.load(state.path)
        assert loaded.written == state.written
        assert loaded.pairs == state.pairs
        assert json.loads((tmp_path / "s.json").read_text())["written"][0] == "Shared Albums/Beach Week/a.JPG", "sorted"

    @pytest.mark.parametrize("section", ["failures", "written", "pairs"])
    @pytest.mark.parametrize("raw", [None, 5])
    def test_a_section_that_is_not_usable_sets_the_whole_file_aside(self, tmp_path, section, raw):
        path = tmp_path / "s.json"
        path.write_text(json.dumps({**_SECTIONS, section: raw}))
        loaded = SharedAlbumsState.load(str(path))
        assert (loaded.failures, loaded.written, loaded.pairs) == ({}, set(), {})
        assert (tmp_path / "s.json.corrupt").exists()

    @pytest.mark.parametrize("section", ["failures", "written", "pairs"])
    def test_a_section_that_is_missing_sets_the_whole_file_aside(self, tmp_path, section):
        path = tmp_path / "s.json"
        path.write_text(json.dumps({k: v for k, v in _SECTIONS.items() if k != section}))
        SharedAlbumsState.load(str(path))
        assert (tmp_path / "s.json.corrupt").exists()


class TestAtomicWrite:
    """The durable write every Shared Albums file goes through."""

    def test_writes_and_replaces(self, tmp_path):
        path = str(tmp_path / "sub" / "state.json")
        atomic_write(path, b"one")
        atomic_write(path, b"two")
        with open(path, "rb") as f:
            assert f.read() == b"two"
        assert os.listdir(tmp_path / "sub") == ["state.json"]

    def test_file_and_folder_are_fsynced_before_returning(self, tmp_path):
        path = str(tmp_path / "state.json")
        synced = []
        real_fsync = os.fsync

        def spy(fd):
            synced.append(os.fstat(fd).st_mode)
            real_fsync(fd)

        with patch("src.shared_albums.os.fsync", side_effect=spy):
            atomic_write(path, b"x")
        assert len(synced) == 2
        assert stat.S_ISREG(synced[0])
        assert stat.S_ISDIR(synced[1])

    def test_content_is_synced_before_the_rename(self, tmp_path):
        order = []
        with (
            patch("src.shared_albums.os.fsync", side_effect=lambda fd: order.append("fsync")),
            patch("src.shared_albums.os.replace", side_effect=lambda a, b: order.append("replace")),
        ):
            atomic_write(str(tmp_path / "state.json"), b"x")
        assert order == ["fsync", "replace", "fsync"]

    def test_failed_replace_leaves_old_file_and_no_temp(self, tmp_path):
        path = str(tmp_path / "state.json")
        atomic_write(path, b"old")
        with patch("src.shared_albums.os.replace", side_effect=OSError("disk full")), pytest.raises(OSError):
            atomic_write(path, b"new")
        assert os.listdir(tmp_path) == ["state.json"]
        with open(path, "rb") as f:
            assert f.read() == b"old"

    def test_folder_that_cannot_be_synced_is_not_an_error(self, tmp_path):
        real_open = os.open

        def no_folders(path, flags, *args):
            if os.path.isdir(path):
                msg = "unsupported"
                raise OSError(msg)
            return real_open(path, flags, *args)

        with patch("src.shared_albums.os.open", side_effect=no_folders):
            atomic_write(str(tmp_path / "state.json"), b"x")
        assert (tmp_path / "state.json").read_bytes() == b"x"
