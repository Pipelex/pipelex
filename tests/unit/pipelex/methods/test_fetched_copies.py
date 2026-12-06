"""The bound on the copies fetch-on-miss keeps in the installed-methods store."""

from __future__ import annotations

import os
import time
from typing import TYPE_CHECKING

import pytest

from pipelex.cli.installed_methods import PROVENANCE_FILENAME
from pipelex.core.method_trees.method_file_store import LOCAL_METHOD_FILES
from pipelex.methods.fetched_copies import bound_fetched_copies, mark_fetched_copy_used

if TYPE_CHECKING:
    from pathlib import Path

    from pytest_mock import MockerFixture

_AN_HOUR_AGO = time.time() - 3600


def _add_copy(store_root: Path, *, name: str, fetched: bool = True, last_used: float = _AN_HOUR_AGO, size: int = 10) -> Path:
    method_dir = store_root / name
    method_dir.mkdir(parents=True)
    (method_dir / "METHODS.toml").write_text("x" * size, encoding="utf-8")
    if fetched:
        provenance_path = method_dir / PROVENANCE_FILENAME
        provenance_path.write_text("{}", encoding="utf-8")
        os.utime(provenance_path, (last_used, last_used))
    return method_dir


@pytest.fixture(name="store_root")
def store_root_fixture(tmp_path: Path, mocker: MockerFixture) -> Path:
    mocker.patch("pipelex.methods.fetched_copies.MAX_KEPT_FETCHED_PACKAGES", 2)
    mocker.patch.object(LOCAL_METHOD_FILES, "held_directories", return_value=set())
    return tmp_path / "methods"


class TestBoundFetchedCopies:
    def test_the_least_recently_used_copies_leave_first(self, store_root: Path) -> None:
        oldest = _add_copy(store_root, name="oldest", last_used=_AN_HOUR_AGO - 100)
        older = _add_copy(store_root, name="older", last_used=_AN_HOUR_AGO - 50)
        newest = _add_copy(store_root, name="newest")

        bound_fetched_copies(store_root=store_root, keep={newest})

        assert not oldest.exists()
        assert older.is_dir()
        assert newest.is_dir()
        assert sorted(entry.name for entry in store_root.iterdir()) == ["newest", "older"]

    def test_a_package_another_installer_wrote_is_never_counted_nor_removed(self, store_root: Path) -> None:
        installed_by_hand = _add_copy(store_root, name="by-hand", fetched=False)
        first = _add_copy(store_root, name="first")
        second = _add_copy(store_root, name="second")

        bound_fetched_copies(store_root=store_root, keep={second})

        assert installed_by_hand.is_dir()
        assert first.is_dir()
        assert second.is_dir()

    def test_the_total_size_is_bounded_too(self, store_root: Path, mocker: MockerFixture) -> None:
        mocker.patch("pipelex.methods.fetched_copies.MAX_KEPT_FETCHED_TOTAL_BYTES", 100)
        large = _add_copy(store_root, name="large", size=90, last_used=_AN_HOUR_AGO - 100)
        small = _add_copy(store_root, name="small", size=20)

        bound_fetched_copies(store_root=store_root, keep={small})

        assert not large.exists()
        assert small.is_dir()

    def test_a_copy_used_lately_or_held_by_a_library_stays(self, store_root: Path, mocker: MockerFixture) -> None:
        held = _add_copy(store_root, name="held", last_used=_AN_HOUR_AGO - 100)
        used_lately = _add_copy(store_root, name="used-lately")
        mark_fetched_copy_used(method_dir=used_lately)
        newest = _add_copy(store_root, name="newest")
        mocker.patch.object(LOCAL_METHOD_FILES, "held_directories", return_value={held})

        bound_fetched_copies(store_root=store_root, keep={newest})

        assert held.is_dir()
        assert used_lately.is_dir()
        assert newest.is_dir()

    def test_marking_a_copy_another_installer_wrote_writes_nothing(self, tmp_path: Path) -> None:
        installed_by_hand = _add_copy(tmp_path, name="by-hand", fetched=False)

        mark_fetched_copy_used(method_dir=installed_by_hand)

        assert not (installed_by_hand / PROVENANCE_FILENAME).exists()

    def test_a_store_that_cannot_be_read_whole_fails_nothing(self, store_root: Path, mocker: MockerFixture) -> None:
        """The pass runs after a good install: a copy removed while it walks the store leaves the store as it is."""
        newest = _add_copy(store_root, name="newest")
        mocker.patch("pipelex.methods.fetched_copies._fetched_copies", side_effect=FileNotFoundError("removed while walked"))

        bound_fetched_copies(store_root=store_root, keep={newest})

        assert newest.is_dir()
