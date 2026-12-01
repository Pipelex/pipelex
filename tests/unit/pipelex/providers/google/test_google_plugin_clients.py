"""The Google plugin builds its image client apart from its text client, since the two do not resend alike."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pipelex.cogt.llm.thinking_mode import ThinkingMode
from pipelex.cogt.model_backends.model_type import ModelType
from pipelex.plugins.sdk_client_registry import SdkClientRegistry
from pipelex.providers.google import google_plugin
from tests.helpers.reasoning_levels import make_llm_spec

if TYPE_CHECKING:
    from pytest_mock import MockerFixture


class TestGooglePluginClients:
    def test_an_image_model_never_reuses_the_text_client_of_its_backend(self, mocker: MockerFixture) -> None:
        """Both models of one backend share an sdk, so one cached client would carry the resends of whichever came first."""
        # A new client per build, so a second build is told apart from a cache hit
        make_client = mocker.patch(
            "pipelex.providers.google.google_factory.GoogleFactory.make_google_client", side_effect=[mocker.MagicMock(), mocker.MagicMock()]
        )
        mocker.patch("pipelex.providers.google.google_llm_worker.GoogleLLMWorker")
        mocker.patch("pipelex.providers.google.google_img_gen_worker.GoogleImgGenWorker")
        sdk_clients = SdkClientRegistry()
        backend = mocker.MagicMock()

        google_plugin._make_google_worker(  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
            inference_model=make_llm_spec(sdk="google", thinking_mode=ThinkingMode.ADAPTIVE, reasoning_levels=None),
            backend=backend,
            sdk_clients=sdk_clients,
            reporting_delegate=None,
        )
        google_plugin._make_google_img_gen_worker(  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
            inference_model=make_llm_spec(sdk="google", thinking_mode=ThinkingMode.NONE, reasoning_levels=None).model_copy(
                update={"model_type": ModelType.IMG_GEN}
            ),
            backend=backend,
            sdk_clients=sdk_clients,
            reporting_delegate=None,
        )

        assert [call.kwargs["is_idempotent"] for call in make_client.call_args_list] == [True, False]
