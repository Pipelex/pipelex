from __future__ import annotations

from importlib.metadata import PackageNotFoundError
from typing import TYPE_CHECKING

import pytest

from pipelex.plugins.inference_backend_registry import require_extra
from pipelex.system.exceptions import MissingDependencyError

if TYPE_CHECKING:
    from pytest_mock import MockerFixture

REGISTRY_MODULE = "pipelex.plugins.inference_backend_registry"
REQUIREMENTS = [
    "core-lib>=9",
    "backport>=9; python_version >= '3'",
    "other-sdk>=9; extra == 'other'",
    "acme-sdk>=3.5; extra == 'acme'",
    "acme-http>=2; extra == 'acme'",
]


class TestRequireExtra:
    @pytest.mark.parametrize(
        ("installed", "unmet"),
        [
            pytest.param({"acme-sdk": "3.5.0", "acme-http": "2.1"}, None, id="all-met"),
            pytest.param({"acme-sdk": "4.0.0rc1", "acme-http": "2.1"}, None, id="prerelease-above-the-floor"),
            pytest.param({"acme-sdk": "3.4.9", "acme-http": "2.1"}, "acme-sdk>=3.5", id="too-old"),
            pytest.param({"acme-sdk": "3.5.0"}, "acme-http>=2", id="one-absent"),
            pytest.param({}, "acme-sdk>=3.5, acme-http>=2", id="all-absent"),
        ],
    )
    def test_the_extra_is_held_to_the_versions_it_declares(self, mocker: MockerFixture, installed: dict[str, str], unmet: str | None) -> None:
        """Only the packages of the extra count: the core ones and another extra's, all absent here, are never named."""

        def version(name: str) -> str:
            if name not in installed:
                raise PackageNotFoundError(name)
            return installed[name]

        mocker.patch(f"{REGISTRY_MODULE}.importlib.metadata.requires", return_value=REQUIREMENTS)
        mocker.patch(f"{REGISTRY_MODULE}.importlib.metadata.version", side_effect=version)

        if unmet is None:
            require_extra(extra="acme", msg="Acme needs it.")
            return
        with pytest.raises(MissingDependencyError) as exc_info:
            require_extra(extra="acme", msg="Acme needs it.")
        assert exc_info.value.dependency_name == unmet
        assert "pipelex[acme]" in str(exc_info.value)
