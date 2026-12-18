"""The entry that retires the Mistral level `reasoning`, exercised on the files it is about.

`reasoning` was the one level of `[inference.llm.mistral.effort_to_level_map]`, sent as Mistral's `reasoning_effort`
`high`. A file seeded from a whole copy of an earlier kit carries the map though nobody chose it, so the entry has to
rewrite the level rather than report it: being `safe`, it is also what a boot replays in memory, and such a file boots.
"""

from typing import Any

import pytest
from pydantic import ValidationError

from pipelex.migration.engine import replay_ledger_over_text
from pipelex.migration.ledger import load_ledger, packaged_migration_dir
from pipelex.providers.mistral.mistral_config import MistralConfig
from pipelex.system.configuration.config_surface import PIPELEX_CONFIG_SURFACE_ID
from pipelex.tools.misc.toml_utils import load_toml_from_content

ENTRY_ID = "pipelex-config@10"

# The whole map as the kit shipped it before the entry, the shape a copied file carries
FILE_NAMING_REASONING = """\
[inference.llm.mistral.effort_to_level_map]
none = "disabled"
minimal = "reasoning"
low = "reasoning"
medium = "reasoning"
high = "reasoning"
xhigh = "reasoning"
max = "reasoning"
"""


def _mistral_section(*, text: str) -> dict[str, Any]:
    document: dict[str, Any] = load_toml_from_content(text)
    section: dict[str, Any] = document["inference"]["llm"]["mistral"]
    return {**section, "default_reasoning_levels": ["high"]}


class TestTheMistralReasoningLevelRetirement:
    def test_reasoning_becomes_high_under_every_effort_and_the_model_accepts_the_file(self) -> None:
        ledger = load_ledger(migration_dir=packaged_migration_dir(), surface_id=PIPELEX_CONFIG_SURFACE_ID)
        replay = replay_ledger_over_text(ledger=ledger, text=FILE_NAMING_REASONING)

        assert replay.blocked == []
        assert [step.entry_id for step in replay.steps] == [ENTRY_ID]
        config = MistralConfig.model_validate(_mistral_section(text=replay.text))
        assert config.effort_to_level_map == {
            "none": "disabled",
            "minimal": "high",
            "low": "high",
            "medium": "high",
            "high": "high",
            "xhigh": "high",
            "max": "high",
        }

    def test_the_model_alone_refuses_reasoning_and_names_the_valid_levels(self) -> None:
        """What makes the rewrite legal: no file the current model accepts can carry the retired level."""
        with pytest.raises(ValidationError) as exc_info:
            MistralConfig.model_validate(_mistral_section(text=FILE_NAMING_REASONING))

        message = str(exc_info.value)
        for level in ("low", "medium", "high", "max", "disabled"):
            assert f"'{level}'" in message
