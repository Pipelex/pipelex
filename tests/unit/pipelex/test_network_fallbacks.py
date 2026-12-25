from pytest_mock import MockerFixture

from pipelex.config import (
    CALLBACK_NAME_RESOLUTION_THREADS_FALLBACK,
    FETCH_TIMEOUT_SECONDS_FALLBACK,
    NAME_RESOLUTION_THREADS_FALLBACK,
    NAME_RESOLUTION_THREADS_PER_RUN_FALLBACK,
    NAME_RESOLUTION_TIMEOUT_SECONDS_FALLBACK,
    PROMPT_MEDIA_BYTES_FALLBACK,
    RUN_URL_TEXT_BYTES_FALLBACK,
    callback_name_resolution_threads,
    fetch_timeout_seconds,
    name_resolution_threads,
    name_resolution_threads_per_run,
    name_resolution_timeout_seconds,
    prompt_media_max_bytes,
    run_url_text_max_bytes,
)
from pipelex.runtime_hub import RuntimeHub
from pipelex.system.configuration.config_loader import ConfigLoader
from pipelex.tools.misc.toml_utils import load_toml_from_path


class TestNetworkFallbacks:
    def test_the_fallbacks_are_the_values_the_shipped_config_sets(self) -> None:
        """A process without a config fetches URLs, loads their text and resolves names under the shipped defaults."""
        shipped_network = load_toml_from_path(ConfigLoader().pipelex_root_dir / "pipelex.toml")["runtime"]["network"]

        assert shipped_network["max_run_url_text_bytes"] == RUN_URL_TEXT_BYTES_FALLBACK
        assert shipped_network["max_prompt_media_bytes"] == PROMPT_MEDIA_BYTES_FALLBACK
        assert shipped_network["fetch_timeout_seconds"] == FETCH_TIMEOUT_SECONDS_FALLBACK
        assert shipped_network["name_resolution_threads"] == NAME_RESOLUTION_THREADS_FALLBACK
        assert shipped_network["name_resolution_threads_per_run"] == NAME_RESOLUTION_THREADS_PER_RUN_FALLBACK
        assert shipped_network["callback_name_resolution_threads"] == CALLBACK_NAME_RESOLUTION_THREADS_FALLBACK
        assert shipped_network["name_resolution_timeout_seconds"] == NAME_RESOLUTION_TIMEOUT_SECONDS_FALLBACK

    def test_without_a_config_the_fallbacks_hold(self, mocker: MockerFixture) -> None:
        mocker.patch.object(RuntimeHub, "_instance", None)

        assert run_url_text_max_bytes() == RUN_URL_TEXT_BYTES_FALLBACK
        assert prompt_media_max_bytes() == PROMPT_MEDIA_BYTES_FALLBACK
        assert fetch_timeout_seconds() == FETCH_TIMEOUT_SECONDS_FALLBACK
        assert name_resolution_threads() == NAME_RESOLUTION_THREADS_FALLBACK
        assert name_resolution_threads_per_run() == NAME_RESOLUTION_THREADS_PER_RUN_FALLBACK
        assert callback_name_resolution_threads() == CALLBACK_NAME_RESOLUTION_THREADS_FALLBACK
        assert name_resolution_timeout_seconds() == NAME_RESOLUTION_TIMEOUT_SECONDS_FALLBACK
