from pathlib import Path

import pytest
from mthds.protocol.problem.registry import CoreCode

from pipelex.errors.problem import ProblemView
from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.validate_bundle import validate_bundle
from tests.integration.pipelex.fixtures.audio_fixtures import TRANSCRIPTION_MODEL, StubAudioPlugin


def _bundle(*, inputs: str | None = '{ call = "Audio" }', output: str = "Transcript", fields: str = f'model = "{TRANSCRIPTION_MODEL}"') -> str:
    inputs_line = "" if inputs is None else f"inputs      = {inputs}"
    return f"""
domain      = "harbour_calls"
description = "Transcribe the harbour master's calls"

[pipe.transcribe_call]
type        = "PipeTranscribe"
description = "Transcribe a call"
{inputs_line}
output      = "{output}"
{fields}
"""


async def _refusal_code(*, directory: Path, content: str) -> tuple[str, str]:
    bundle_path = directory / "bundle.mthds"
    bundle_path.write_text(content, encoding="utf-8")
    with pytest.raises(ValidateBundleError) as raised:
        await validate_bundle(mthds_file_path=bundle_path, library_dirs=[directory])
    problem = raised.value.to_problem(view=ProblemView.CALLER)
    (problem_item,) = problem.errors or []
    return problem_item.code, str(raised.value)


@pytest.mark.asyncio(loop_scope="class")
class TestPipeTranscribeLoadRefusals:
    @pytest.mark.parametrize(
        ("inputs", "output", "fields", "expected_code", "expected_text"),
        [
            ('{ call = "Audio", note = "Text" }', "Transcript", "", CoreCode.METHOD_SCHEMA_VIOLATION, "exactly one input"),
            ("{}", "Transcript", "", CoreCode.METHOD_SCHEMA_VIOLATION, "exactly one input"),
            (None, "Transcript", "", CoreCode.METHOD_SCHEMA_VIOLATION, "inputs"),
            ('{ calls = "Audio[]" }', "Transcript", "", CoreCode.METHOD_SCHEMA_VIOLATION, "carries no multiplicity"),
            ('{ call = "Audio?" }', "Transcript", "", CoreCode.METHOD_SCHEMA_VIOLATION, "cannot be optional"),
            ('{ call = "Audio" }', "Transcript[]", "", CoreCode.METHOD_SCHEMA_VIOLATION, "PipeBatch"),
            ('{ call = "Audio" }', "Transcript", 'language = "en_US"', CoreCode.METHOD_SCHEMA_VIOLATION, "BCP 47"),
            ('{ call = "Audio" }', "Transcript", 'language = ""', CoreCode.METHOD_SCHEMA_VIOLATION, "BCP 47"),
            ('{ call = "Audio" }', "Transcript", 'vocabulary = ["Lefèvre", " "]', CoreCode.METHOD_SCHEMA_VIOLATION, "blank"),
            ('{ call = "Audio" }', "Transcript", "vocabulary = []", CoreCode.METHOD_SCHEMA_VIOLATION, "vocabulary"),
            ('{ call = "Text" }', "Transcript", "", CoreCode.METHOD_INPUT_CONCEPT_MISMATCH, "reads a recording"),
            ('{ call = "Audio" }', "Page", "", CoreCode.METHOD_OUTPUT_CONCEPT_MISMATCH, "a Transcript or a Text"),
            ('{ call = "Audio" }', "Text", "speakers = true", CoreCode.METHOD_OUTPUT_CONCEPT_MISMATCH, "nowhere to put a speaker"),
        ],
        ids=[
            "two-inputs",
            "no-input",
            "missing-inputs",
            "list-input",
            "optional-input",
            "list-output",
            "language-tag",
            "empty-language",
            "blank-vocabulary-entry",
            "empty-vocabulary",
            "not-audio",
            "not-a-transcript",
            "speakers-into-text",
        ],
    )
    async def test_a_pipe_breaking_the_language_s_rules_is_refused(
        self, tmp_path: Path, inputs: str | None, output: str, fields: str, expected_code: str, expected_text: str
    ) -> None:
        code, message = await _refusal_code(
            directory=tmp_path, content=_bundle(inputs=inputs, output=output, fields=f'model = "$transcribe-speakers"\n{fields}')
        )
        assert code == expected_code
        assert expected_text in message

    async def test_a_step_naming_no_model_where_the_deck_names_none_is_refused(self, tmp_path: Path) -> None:
        code, message = await _refusal_code(directory=tmp_path, content=_bundle(fields=""))
        assert code == CoreCode.MODEL_UNSPECIFIED
        assert "names no transcription model" in message

    @pytest.mark.parametrize(
        ("fields", "expected_text"),
        [
            ('vocabulary = ["Lefèvre", "Saint-Malo", "Cancale", "Dinard"]', "a vocabulary of 4 entries"),
        ],
        ids=["vocabulary-too-long"],
    )
    async def test_a_step_asking_what_its_served_model_cannot_do_is_refused_when_it_loads(
        self, tmp_path: Path, stub_audio_plugin: StubAudioPlugin, fields: str, expected_text: str
    ) -> None:
        """The served model's spec says it takes three vocabulary entries, so a fourth is refused before any run."""
        code, message = await _refusal_code(directory=tmp_path, content=_bundle(fields=f'model = "{TRANSCRIPTION_MODEL}"\n{fields}'))
        assert code == CoreCode.MODEL_CAPABILITY_UNSUPPORTED
        assert expected_text in message
        assert stub_audio_plugin.transcription_jobs == []

    async def test_an_unknown_model_s_capabilities_are_not_checked(self, tmp_path: Path) -> None:
        """A preset naming a model no backend of this boot serves is accepted, whatever it asks of the model."""
        bundle_path = tmp_path / "bundle.mthds"
        bundle_path.write_text(
            _bundle(fields='model = "$transcribe-any-format"\nspeakers = true\nvocabulary = ["a", "b", "c", "d", "e"]'), encoding="utf-8"
        )
        await validate_bundle(mthds_file_path=bundle_path, library_dirs=[tmp_path])
