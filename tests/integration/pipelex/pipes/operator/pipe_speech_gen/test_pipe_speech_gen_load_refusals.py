from pathlib import Path

import pytest
from mthds.protocol.problem.registry import CoreCode

from pipelex.errors.problem import ProblemView
from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.validate_bundle import validate_bundle
from tests.integration.pipelex.fixtures.audio_fixtures import SPEECH_GEN_MODEL, StubAudioPlugin

_DOMAIN = "harbour_minutes"


def _bundle(
    *, inputs: str = '{ summary = "Text" }', output: str = "Audio", text: str = "$summary", fields: str = 'model = "$speech-narration"'
) -> str:
    return f"""
domain      = "{_DOMAIN}"
description = "Read the harbour board's minutes aloud"

[concept.Meeting]
description = "A meeting of the harbour board"

[concept.Meeting.structure]
title     = {{ type = "text", description = "The title of the meeting", required = true }}
recording = {{ type = "concept", concept_ref = "native.Audio", description = "The recording of the meeting" }}

[pipe.read_aloud]
type        = "PipeSpeechGen"
description = "Read aloud"
inputs      = {inputs}
output      = "{output}"
text        = "{text}"
{fields}
"""


async def _refusal(*, directory: Path, content: str) -> tuple[str, str, dict[str, object]]:
    bundle_path = directory / "bundle.mthds"
    bundle_path.write_text(content, encoding="utf-8")
    with pytest.raises(ValidateBundleError) as raised:
        await validate_bundle(mthds_file_path=bundle_path, library_dirs=[directory])
    problem = raised.value.to_problem(view=ProblemView.CALLER)
    (problem_item,) = problem.errors or []
    params = problem_item.params.as_wire() if problem_item.params is not None else {}
    return problem_item.code, str(raised.value), params


@pytest.mark.asyncio(loop_scope="class")
class TestPipeSpeechGenLoadRefusals:
    @pytest.mark.parametrize(
        ("inputs", "output", "text", "fields", "expected_code", "expected_text"),
        [
            ('{ summary = "Text" }', "Audio", "", "", CoreCode.METHOD_SCHEMA_VIOLATION, "cannot be empty"),
            ('{ summary = "Text" }', "Audio", " ", "", CoreCode.METHOD_SCHEMA_VIOLATION, "cannot be empty"),
            ('{ summary = "Text" }', "Audio", "$summary", 'voice = " "', CoreCode.METHOD_SCHEMA_VIOLATION, "cannot be blank"),
            ('{ summary = "Text" }', "Audio", "$summary", "speed = 3", CoreCode.METHOD_SCHEMA_VIOLATION, "speed"),
            ('{ summary = "Text" }', "Audio", "$summary", 'output_format = "flac"', CoreCode.METHOD_SCHEMA_VIOLATION, "output_format"),
            ('{ summary = "Text" }', "Audio[]", "$summary", "", CoreCode.METHOD_SCHEMA_VIOLATION, "PipeBatch"),
            ('{ summary = "Text", title = "Text" }', "Audio", "$summary", "", CoreCode.METHOD_INPUT_UNUSED, "never read"),
            ('{ summary = "Text" }', "Text", "$summary", "", CoreCode.METHOD_OUTPUT_CONCEPT_MISMATCH, "produces an Audio"),
        ],
        ids=["empty-text", "blank-text", "blank-voice", "speed-out-of-range", "unknown-format", "list-output", "unread-input", "not-audio"],
    )
    async def test_a_pipe_breaking_the_language_s_rules_is_refused(
        self, tmp_path: Path, inputs: str, output: str, text: str, fields: str, expected_code: str, expected_text: str
    ) -> None:
        code, message, _ = await _refusal(
            directory=tmp_path, content=_bundle(inputs=inputs, output=output, text=text, fields=f'model = "$speech-narration"\n{fields}')
        )
        assert code == expected_code
        assert expected_text in message

    @pytest.mark.parametrize(
        ("inputs", "text", "variable_path", "points_to"),
        [
            ('{ recording = "Audio" }', "Listen: $recording", "recording", "PipeTranscribe"),
            ('{ meeting = "Meeting" }', "$meeting.title: $meeting.recording", "meeting.recording", "PipeTranscribe"),
            ('{ photo = "Image" }', "Look: $photo", "photo", "speaks text only"),
            ('{ report = "Document" }', "Read: $report", "report", "speaks text only"),
            ('{ photos = "Image[]" }', "Look: {{ photos[0] }}", "photos[0]", "speaks text only"),
        ],
        ids=["audio", "nested-audio", "image", "document", "image-item"],
    )
    async def test_a_text_reaching_a_file_is_refused(self, tmp_path: Path, inputs: str, text: str, variable_path: str, points_to: str) -> None:
        """Only text is spoken: the text reaching an Audio, an Image or a Document is refused on its `text` field."""
        code, _, params = await _refusal(directory=tmp_path, content=_bundle(inputs=inputs, text=text))
        assert code == CoreCode.METHOD_SCHEMA_VIOLATION
        assert params["field_path"] == "pipe.read_aloud.text"
        finding = str(params["finding"])
        assert f"'{variable_path}'" in finding
        assert points_to in finding

    async def test_a_field_of_a_recording_holding_text_is_spoken(self, tmp_path: Path) -> None:
        bundle_path = tmp_path / "bundle.mthds"
        bundle_path.write_text(_bundle(inputs='{ recording = "Audio" }', text="Now playing: $recording.title"), encoding="utf-8")
        await validate_bundle(mthds_file_path=bundle_path, library_dirs=[tmp_path])

    @pytest.mark.parametrize(
        ("inputs", "text"),
        [
            ('{ summary = "Text", photo = "Image?" }', "$summary{% if photo %} A photo came with it.{% endif %}"),
            ('{ photos = "Image[]" }', "There are {{ photos|length }} photos."),
            ('{ report = "Document?" }', "{% if report is defined %}A report came with it.{% endif %}"),
        ],
        ids=["image-presence", "image-count", "document-presence"],
    )
    async def test_a_text_asking_whether_a_file_is_there_or_counting_files_is_spoken(self, tmp_path: Path, inputs: str, text: str) -> None:
        """A presence check and a count render no file, so they are spoken, as they are for a recording."""
        bundle_path = tmp_path / "bundle.mthds"
        bundle_path.write_text(_bundle(inputs=inputs, text=text), encoding="utf-8")
        await validate_bundle(mthds_file_path=bundle_path, library_dirs=[tmp_path])

    async def test_a_step_naming_no_model_where_the_deck_names_none_is_refused(self, tmp_path: Path) -> None:
        code, message, _ = await _refusal(directory=tmp_path, content=_bundle(fields=""))
        assert code == CoreCode.MODEL_UNSPECIFIED
        assert "names no speech_gen model" in message

    @pytest.mark.parametrize(
        ("fields", "capability"),
        [
            ('voice = "en-GB-RyanNeural"', "the voice 'en-GB-RyanNeural'"),
            (f'model = {{ model = "{SPEECH_GEN_MODEL}", voice = "en-GB-RyanNeural" }}', "the voice 'en-GB-RyanNeural'"),
            ('output_format = "ogg_opus"', "the ogg_opus output format"),
        ],
        ids=["voice", "setting-voice", "output-format"],
    )
    async def test_a_step_asking_what_its_served_model_cannot_do_is_refused_when_it_loads(
        self, tmp_path: Path, stub_audio_plugin: StubAudioPlugin, fields: str, capability: str
    ) -> None:
        """The served model speaks with two voices and writes MP3 and WAV, so another voice or format is refused before any run."""
        model_line = "" if fields.startswith("model") else f'model = "{SPEECH_GEN_MODEL}"\n'
        code, _, params = await _refusal(directory=tmp_path, content=_bundle(fields=f"{model_line}{fields}"))
        assert code == CoreCode.MODEL_CAPABILITY_UNSUPPORTED
        assert params == {"model": SPEECH_GEN_MODEL, "capability": capability}
        assert stub_audio_plugin.speech_gen_jobs == []

    async def test_an_unknown_model_s_voice_is_not_checked(self, tmp_path: Path) -> None:
        bundle_path = tmp_path / "bundle.mthds"
        bundle_path.write_text(
            _bundle(fields='model = "$speech-narration"\nvoice = "any-voice-at-all"\noutput_format = "ogg_opus"'), encoding="utf-8"
        )
        await validate_bundle(mthds_file_path=bundle_path, library_dirs=[tmp_path])
