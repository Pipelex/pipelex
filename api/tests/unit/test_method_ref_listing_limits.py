"""What reading a fetched package may cost: the match steps of its listings, and how many packages it ships.

The clone cache is stubbed with a local git repository (`install_method_package` in conftest), so the packages are read
from a commit's git objects, staged and listed as a request's are.
"""

from collections.abc import Callable
from pathlib import Path

import pytest
from pipelex.libraries.exceptions import MethodTreeLoadError
from pipelex.libraries.method_trees import list_package_method_tree
from pipelex.methods.fetch_limits import DEFAULT_MAX_FETCHED_PACKAGE_FILES, DEFAULT_MAX_FETCHED_PACKAGE_MATCH_STEPS
from pipelex.methods.package_reason import MethodPackageReason
from pytest_mock import MockerFixture

from pipelex_api.exceptions import RequestMethodError
from pipelex_api.limits import DEFAULT_MAX_METHOD_DEPENDENCIES
from pipelex_api.method_source import fetched_method
from tests.unit._constants import STUB_CALLER_IDENTITY, STUB_METHOD_ADDRESS, VALID_MTHDS
from tests.unit._problems import problem_of

_METHOD_REF = f"{STUB_METHOD_ADDRESS}@v0.1.0"
_STEPS_LIMIT = "pipelex_api.method_source.MAX_FETCHED_PACKAGE_MATCH_STEPS"
_LISTER = "pipelex_api.method_source.list_package_method_tree"
_GITIGNORE = "".join(f"draft_{index}.mthds\n" for index in range(20))


def _shipped_packages(*, count: int, gitignore: str | None = None) -> dict[str, str]:
    """The files of `count` packages a package ships, each a manifest, a bundle, and a `.gitignore` when one is given."""
    files: dict[str, str] = {}
    for index in range(count):
        prefix = f".mthds/methods/shipped_{index}"
        files[f"{prefix}/METHODS.toml"] = (
            f'[package]\nname = "shipped_{index}"\naddress = "github.com/invented/shipped-lib"\n'
            'version = "0.1.0"\ndescription = "An invented shipped package"\n'
        )
        files[f"{prefix}/shipped.mthds"] = f'domain = "shipped_{index}"\n'
        if gitignore is not None:
            files[f"{prefix}/.gitignore"] = gitignore
    return files


class TestMethodRefListingLimits:
    def test_a_fetched_package_past_the_step_limit_is_refused_by_its_address(
        self, mocker: MockerFixture, install_method_package: Callable[..., Path]
    ) -> None:
        install_method_package(files={"documents.mthds": VALID_MTHDS, ".gitignore": _GITIGNORE})
        mocker.patch(_STEPS_LIMIT, len(_GITIGNORE))

        with pytest.raises(MethodTreeLoadError) as exc_info:
            fetched_method(_METHOD_REF, caller_identity=STUB_CALLER_IDENTITY)

        assert exc_info.value.problem_params() == {"reason": MethodPackageReason.TOO_MANY_MATCH_STEPS, "limit": len(_GITIGNORE)}
        assert STUB_METHOD_ADDRESS in exc_info.value.message

    def test_the_shipped_packages_share_one_step_limit(self, mocker: MockerFixture, install_method_package: Callable[..., Path]) -> None:
        """The package's own tree may take the whole limit, and the packages it ships an equal part each of as many steps again."""
        install_method_package(files={"documents.mthds": VALID_MTHDS, **_shipped_packages(count=4)})
        lister = mocker.patch(_LISTER, wraps=list_package_method_tree)

        fetched = fetched_method(_METHOD_REF, caller_identity=STUB_CALLER_IDENTITY)

        assert len(fetched.request_method.dependencies) == 4
        listed_steps = [call.kwargs["limits"].max_match_steps for call in lister.call_args_list]
        assert listed_steps == [DEFAULT_MAX_FETCHED_PACKAGE_MATCH_STEPS, *[DEFAULT_MAX_FETCHED_PACKAGE_MATCH_STEPS // 4] * 4]

    def test_a_shipped_package_past_its_share_is_refused(self, mocker: MockerFixture, install_method_package: Callable[..., Path]) -> None:
        """The package's own tree lists under the limit, of which each shipped package holds a quarter."""
        install_method_package(files={"documents.mthds": VALID_MTHDS, **_shipped_packages(count=4, gitignore=_GITIGNORE)})
        mocker.patch(_STEPS_LIMIT, 4 * len(_GITIGNORE))

        with pytest.raises(MethodTreeLoadError) as exc_info:
            fetched_method(_METHOD_REF, caller_identity=STUB_CALLER_IDENTITY)

        assert exc_info.value.problem_params() == {"reason": MethodPackageReason.TOO_MANY_MATCH_STEPS, "limit": len(_GITIGNORE)}
        assert ".mthds/methods/shipped_0/" in exc_info.value.message

    @pytest.mark.parametrize("shipped_count", [2, 3])
    def test_the_shipped_packages_are_counted_before_any_tree_is_listed(
        self, mocker: MockerFixture, install_method_package: Callable[..., Path], shipped_count: int
    ) -> None:
        install_method_package(files={"documents.mthds": VALID_MTHDS, **_shipped_packages(count=shipped_count)})
        mocker.patch("pipelex_api.method_tree_request.MAX_METHOD_DEPENDENCIES", 2)
        lister = mocker.patch(_LISTER, wraps=list_package_method_tree)

        if shipped_count == 2:
            assert len(fetched_method(_METHOD_REF, caller_identity=STUB_CALLER_IDENTITY).request_method.dependencies) == 2
            return
        with pytest.raises(RequestMethodError) as exc_info:
            fetched_method(_METHOD_REF, caller_identity=STUB_CALLER_IDENTITY)

        assert problem_of(exc_info.value)["params"] == {"reason": "too_many_dependencies", "limit": 2}
        lister.assert_not_called()

    def test_a_full_package_under_many_patterns_is_read_under_the_default_limits(self, install_method_package: Callable[..., Path]) -> None:
        """As many files as a fetched package may hold, most in one of as many shipped packages as a method may carry."""
        patterns = "".join(f"build_{index}/**/*.draft{index}\n" for index in range(200))
        shipped = _shipped_packages(count=DEFAULT_MAX_METHOD_DEPENDENCIES)
        files = {"documents.mthds": VALID_MTHDS, ".gitignore": patterns, ".mthds/methods/shipped_0/.gitignore": patterns, **shipped}
        # The manifest `install_method_package` writes is the last file of the package.
        for index in range(DEFAULT_MAX_FETCHED_PACKAGE_FILES - 1 - len(files)):
            files[f".mthds/methods/shipped_0/folder_{index % 8}/note_{index}.md"] = "note"
        install_method_package(files=files)

        dependencies = fetched_method(_METHOD_REF, caller_identity=STUB_CALLER_IDENTITY).request_method.dependencies

        assert len(dependencies) == DEFAULT_MAX_METHOD_DEPENDENCIES
