from __future__ import annotations

import importlib.metadata
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest

from pipelex.plugins.inference_backend_registry import InferenceFamily
from pipelex.plugins.registrar import PluginRegistrar
from pipelex.providers.mistral.mistral_plugin import MistralPlugin
from pipelex.system.exceptions import MissingDependencyError

if TYPE_CHECKING:
    from pytest_mock import MockerFixture

    from pipelex.system.configuration.configs import PipelexConfig


class TestMistralPluginGuard:
    @pytest.fixture
    def registrar_with_an_older_sdk(self, mocker: MockerFixture) -> PluginRegistrar:
        installed_version = importlib.metadata.version

        def version(name: str) -> str:
            return "3.4.0" if name == "mistralai" else installed_version(name)

        mocker.patch("pipelex.plugins.inference_backend_registry.importlib.metadata.version", side_effect=version)
        registrar = PluginRegistrar(config=cast("PipelexConfig", SimpleNamespace()))
        MistralPlugin().register(registrar)
        return registrar

    @pytest.mark.parametrize("family", [InferenceFamily.LLM, InferenceFamily.EXTRACT])
    def test_a_worker_refuses_an_sdk_older_than_the_extra_asks(self, registrar_with_an_older_sdk: PluginRegistrar, family: InferenceFamily) -> None:
        """Mistralai 3.4 imports as well as 3.5 does, and leaves the effort `max` out of the request without an error."""
        unused: Any = None
        with pytest.raises(MissingDependencyError, match=r"pipelex\[mistralai\]") as exc_info:
            registrar_with_an_older_sdk.inference_backends[family, "mistral"](
                inference_model=unused, backend=unused, sdk_clients=unused, reporting_delegate=None
            )
        assert exc_info.value.dependency_name.startswith("mistralai>=")

    def test_the_request_check_refuses_it_too(self, registrar_with_an_older_sdk: PluginRegistrar) -> None:
        unused: Any = None
        check_request = registrar_with_an_older_sdk.llm_request_checks["mistral"]
        with pytest.raises(MissingDependencyError, match=r"pipelex\[mistralai\]"):
            check_request.check(inference_model=unused, job_params=unused, is_structured=False)

    @pytest.mark.asyncio
    async def test_the_model_listing_refuses_it_too(self, registrar_with_an_older_sdk: PluginRegistrar) -> None:
        unused: Any = None
        with pytest.raises(MissingDependencyError, match=r"pipelex\[mistralai\]"):
            await registrar_with_an_older_sdk.model_listers["mistral"](
                sdk="mistral", backend_name="mistral", backend=unused, flat=True, any_listed=False
            )
