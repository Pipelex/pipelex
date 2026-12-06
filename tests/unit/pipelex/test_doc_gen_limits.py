from pytest_mock import MockerFixture

from pipelex.config import DOC_GEN_LIMITS_FALLBACK, doc_gen_limits, get_config
from pipelex.runtime_hub import RuntimeHub
from pipelex.system.configuration.config_loader import ConfigLoader
from pipelex.tools.misc.toml_utils import load_toml_from_path


class TestDocGenLimits:
    def test_the_fallback_is_the_value_the_shipped_config_sets(self) -> None:
        """The limits a process without a config lays out and prints a document under are the shipped defaults."""
        shipped_config = load_toml_from_path(ConfigLoader().pipelex_root_dir / "pipelex.toml")

        assert shipped_config["runtime"]["doc_gen_limits"] == DOC_GEN_LIMITS_FALLBACK.model_dump()

    def test_without_a_config_the_limits_still_hold(self, mocker: MockerFixture) -> None:
        mocker.patch.object(RuntimeHub, "_instance", None)

        assert doc_gen_limits() == DOC_GEN_LIMITS_FALLBACK

    def test_a_loaded_config_sets_the_limits(self, mocker: MockerFixture) -> None:
        mocker.patch.object(get_config().runtime.doc_gen_limits, "max_layout_cells", 1234)

        assert doc_gen_limits().max_layout_cells == 1234
