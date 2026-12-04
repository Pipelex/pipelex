from typing import Any

import pytest
from pydantic import ValidationError

from pipelex.pipe_operators.transcribe.pipe_transcribe_blueprint import PipeTranscribeBlueprint
from tests.unit.pipelex.pipe_operators.pipe_transcribe.data import LanguageTagCases


def _blueprint_fields(*, language: str) -> dict[str, Any]:
    return {
        "type": "PipeTranscribe",
        "description": "Transcribe a call",
        "inputs": {"call": "Audio"},
        "output": "Transcript",
        "language": language,
    }


class TestPipeTranscribeBlueprintLanguage:
    @pytest.mark.parametrize("language", LanguageTagCases.WELL_FORMED)
    def test_a_well_formed_language_tag_is_accepted(self, language: str):
        blueprint = PipeTranscribeBlueprint.model_validate(_blueprint_fields(language=language))
        assert blueprint.language == language

    @pytest.mark.parametrize("language", LanguageTagCases.MALFORMED)
    def test_a_malformed_language_tag_is_refused(self, language: str):
        with pytest.raises(ValidationError) as exc_info:
            PipeTranscribeBlueprint.model_validate(_blueprint_fields(language=language))
        assert "is a BCP 47 language tag" in str(exc_info.value)
