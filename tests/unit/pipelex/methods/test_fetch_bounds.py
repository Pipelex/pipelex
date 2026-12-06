"""The bounds on fetching on a miss: failed fetches remembered, a count and a time per load, and what a load would fetch."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from mthds.package.discovery import MANIFEST_FILENAME

from pipelex.cli.installed_methods import install_method_package
from pipelex.methods.exceptions import MethodDependencyFetchError, MethodFetchError
from pipelex.methods.fetch_on_miss import LoadFetches, addresses_to_fetch, resolve_address_based_method
from pipelex.methods.method_ref import parse_method_ref

if TYPE_CHECKING:
    from pathlib import Path

    from pytest_mock import MockerFixture

FULL_ADDRESS = "github.com/pipelex-tests/fom-methods/scoring"

MANIFEST = """\
[package]
name = "scoring"
address = "github.com/pipelex-tests/fom-methods"
version = "0.1.0"
description = "A test package for the fetch bounds"
"""


def _make_package_dir(base: Path) -> Path:
    package_dir = base / "fetched-pkg"
    package_dir.mkdir(parents=True)
    (package_dir / MANIFEST_FILENAME).write_text(MANIFEST, encoding="utf-8")
    (package_dir / "scoring.mthds").write_text("# placeholder", encoding="utf-8")
    return package_dir


@pytest.fixture(name="isolated_methods_dirs")
def isolated_methods_dirs_fixture(tmp_path: Path, mocker: MockerFixture) -> Path:
    global_dir = tmp_path / "global-methods"
    mocker.patch("pipelex.cli.installed_methods.GLOBAL_METHODS_DIR", global_dir)
    mocker.patch("pipelex.cli.installed_methods.PROJECT_METHODS_DIR", tmp_path / "project-methods")
    return global_dir


class TestFetchBounds:
    @pytest.mark.usefixtures("isolated_methods_dirs")
    def test_a_failed_fetch_is_not_tried_again_at_once(self, mocker: MockerFixture) -> None:
        """A reference whose fetch just failed is answered with that failure, the fetch not run again."""
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        fetch_mock = mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", side_effect=MethodFetchError("repository not found"))

        with pytest.raises(MethodDependencyFetchError, match="repository not found"):
            resolve_address_based_method(full_address=FULL_ADDRESS)
        with pytest.raises(MethodDependencyFetchError, match="repository not found") as second_info:
            resolve_address_based_method(full_address=FULL_ADDRESS)

        assert fetch_mock.call_count == 1
        assert "fetches it again 60 seconds after the failed fetch" in str(second_info.value)

    @pytest.mark.usefixtures("isolated_methods_dirs")
    def test_a_failed_fetch_is_tried_again_once_its_time_has_passed(self, mocker: MockerFixture) -> None:
        """Past the retry time, the reference is fetched again."""
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        mocker.patch("pipelex.methods.fetch_on_miss.FAILED_FETCH_RETRY_SECONDS", 0)
        fetch_mock = mocker.patch("pipelex.methods.fetch_on_miss.fetch_method_package", side_effect=MethodFetchError("repository not found"))

        for _attempt in range(2):
            with pytest.raises(MethodDependencyFetchError):
                resolve_address_based_method(full_address=FULL_ADDRESS)

        assert fetch_mock.call_count == 2

    def test_a_load_fetches_no_more_than_its_count(self, mocker: MockerFixture) -> None:
        """Past the count one load fetches, the next fetch of the load is refused."""
        mocker.patch("pipelex.methods.fetch_on_miss.MAX_FETCHES_PER_LOAD", 1)
        load_fetches = LoadFetches()
        load_fetches.claim(ref=parse_method_ref(FULL_ADDRESS))

        with pytest.raises(MethodDependencyFetchError, match="as many as one load fetches"):
            load_fetches.claim(ref=parse_method_ref("github.com/pipelex-tests/fom-methods/other"))

    def test_a_load_fetches_no_longer_than_its_time(self, mocker: MockerFixture) -> None:
        """Once the load's time for fetching has run out, its next fetch is refused."""
        mocker.patch("pipelex.methods.fetch_on_miss.LOAD_FETCH_SECONDS", 10)
        mocker.patch("pipelex.methods.fetch_on_miss.monotonic", side_effect=[100.0, 111.0])
        load_fetches = LoadFetches()
        load_fetches.claim(ref=parse_method_ref(FULL_ADDRESS))

        with pytest.raises(MethodDependencyFetchError, match="spent its 10 seconds of fetching"):
            load_fetches.claim(ref=parse_method_ref("github.com/pipelex-tests/fom-methods/other"))

    def test_addresses_to_fetch_lists_only_what_nothing_answers(self, isolated_methods_dirs: Path, tmp_path: Path, mocker: MockerFixture) -> None:
        """An installed package, an address that is not fetchable and a second tag of one address are not fetches."""
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=True)
        install_method_package(package_dir=_make_package_dir(tmp_path), name="scoring", methods_dir=isolated_methods_dirs)
        other_address = "github.com/pipelex-tests/fom-methods/other"

        to_fetch = addresses_to_fetch(
            full_addresses=[FULL_ADDRESS, "example.com/foo/bar", f"{other_address}@v1.0.0", f"{other_address}@v2.0.0"],
        )

        assert to_fetch == [f"{other_address}@v1.0.0"]

    @pytest.mark.usefixtures("isolated_methods_dirs")
    def test_addresses_to_fetch_is_empty_when_fetching_is_off(self, mocker: MockerFixture) -> None:
        mocker.patch("pipelex.methods.fetch_on_miss.is_method_fetch_on_miss_enabled", return_value=False)

        assert addresses_to_fetch(full_addresses=[FULL_ADDRESS]) == []
