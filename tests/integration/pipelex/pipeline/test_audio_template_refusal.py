"""Pin: no language model listens to audio through a template.

A ``PipeLLM`` prompt variable whose path reaches an ``Audio``, a single value or a list, is refused when the bundle
loads, as ``method.schema_violation`` located on the template field, its finding pointing to PipeTranscribe. What is
refused is the path, not the root input: a field of the recording that holds text, such as ``$recording.title``, is
read as text (MTHDS ``mthds-format.md``, "No model listens to audio through a template").
"""

from pathlib import Path

import pytest
from mthds.protocol.problem.registry import CoreCode

from pipelex.core.pipes.exceptions import PipeLoadRefusalError
from pipelex.errors.problem import ProblemView
from pipelex.pipe_operators.llm.exceptions import PipeLLMFactoryError
from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.validate_bundle import validate_bundle

_DOMAIN = "harbour_meetings"


def _bundle(*, inputs: str, prompt: str, field: str = "prompt") -> str:
    return f"""
domain      = "{_DOMAIN}"
description = "Read the harbour board's meetings"

[concept.Meeting]
description = "A meeting of the harbour board"

[concept.Meeting.structure]
title     = {{ type = "text", description = "The title of the meeting", required = true }}
recording = {{ type = "concept", concept_ref = "native.Audio", description = "The recording of the meeting" }}

[pipe.summarize_meeting]
type        = "PipeLLM"
description = "Summarize the meeting"
inputs      = {inputs}
output      = "Text"
{field}     = "{prompt}"
"""


def _write_bundle(*, directory: Path, content: str) -> Path:
    bundle_path = directory / "bundle.mthds"
    bundle_path.write_text(content, encoding="utf-8")
    return bundle_path


@pytest.mark.asyncio(loop_scope="class")
class TestAudioTemplateRefusal:
    @pytest.mark.parametrize(
        ("inputs", "prompt", "field", "variable_path"),
        [
            ('{ recording = "Audio" }', "Summarize this meeting: $recording", "prompt", "recording"),
            ('{ recordings = "Audio[]" }', "Summarize these meetings: $recordings", "prompt", "recordings"),
            ('{ meeting = "Meeting" }', "Summarize $meeting.title from its recording: $meeting.recording", "prompt", "meeting.recording"),
            ('{ recording = "Audio" }', "You summarize this meeting: $recording", "system_prompt", "recording"),
            ('{ meeting = "Meeting" }', "Summarize {{ meeting['recording'] }}", "prompt", "meeting.recording"),
            ('{ meetings = "Meeting[]" }', "{% for item in meetings %}{{ item.recording }}{% endfor %}", "prompt", "item.recording"),
            ('{ meetings = "Meeting[]" }', "Summarize {{ meetings[0].recording }}", "prompt", "meetings[0].recording"),
            ('{ recordings = "Audio[]" }', "{% for item in recordings %}{{ item }}{% endfor %}", "prompt", "item"),
            ('{ recording = "Audio?" }', "{% if recording %}Summarize {{ recording }}{% endif %}", "prompt", "recording"),
        ],
        ids=[
            "single",
            "list",
            "nested-field",
            "system-prompt",
            "string-subscript",
            "loop-variable",
            "index-subscript",
            "loop-variable-over-recordings",
            "guarded-optional-rendered",
        ],
    )
    async def test_a_prompt_reaching_an_audio_is_refused_pointing_to_pipe_transcribe(
        self, tmp_path: Path, inputs: str, prompt: str, field: str, variable_path: str
    ) -> None:
        content = _bundle(inputs=inputs, prompt=prompt, field=field)
        if field == "system_prompt":
            content += 'prompt      = "Write the summary."\n'
        bundle_path = _write_bundle(directory=tmp_path, content=content)

        with pytest.raises(ValidateBundleError) as raised:
            await validate_bundle(mthds_file_path=bundle_path, library_dirs=[tmp_path])

        assert isinstance(raised.value.__cause__, PipeLoadRefusalError)
        refusal = raised.value.__cause__.__cause__
        assert isinstance(refusal, PipeLLMFactoryError)
        assert refusal.to_problem(view=ProblemView.CALLER).code == CoreCode.METHOD_SCHEMA_VIOLATION
        assert refusal.given_params["field_path"] == f"pipe.summarize_meeting.{field}"
        finding = refusal.given_params["finding"]
        assert f"'{variable_path}'" in finding
        assert "PipeTranscribe" in finding
        (problem_item,) = raised.value.to_problem(view=ProblemView.CALLER).errors or []
        assert problem_item.code == CoreCode.METHOD_SCHEMA_VIOLATION
        (item,) = raised.value.validation_error_items()
        assert item.pipe_code == "summarize_meeting"
        assert "PipeTranscribe" in item.message

    async def test_an_inherited_domain_system_prompt_reaching_an_audio_is_refused(self, tmp_path: Path) -> None:
        # A pipe with no system prompt of its own renders its domain's, which its inputs fill like its own. The pipe's
        # prompt reads the recording's title, which is text, so the input counts as read and only the domain's prompt is refused.
        content = _bundle(inputs='{ recording = "Audio" }', prompt="Write the summary of $recording.title.").replace(
            'description = "Read the harbour board\'s meetings"\n',
            'description = "Read the harbour board\'s meetings"\nsystem_prompt = "You summarize this meeting: $recording"\n',
            1,
        )
        bundle_path = _write_bundle(directory=tmp_path, content=content)

        with pytest.raises(ValidateBundleError) as raised:
            await validate_bundle(mthds_file_path=bundle_path, library_dirs=[tmp_path])

        refusal = raised.value.__cause__.__cause__ if raised.value.__cause__ else None
        assert isinstance(refusal, PipeLLMFactoryError)
        assert refusal.to_problem(view=ProblemView.CALLER).code == CoreCode.METHOD_SCHEMA_VIOLATION
        assert refusal.given_params["field_path"] == "system_prompt"
        assert "'recording'" in refusal.given_params["finding"]
        assert f"system prompt of domain '{_DOMAIN}', which pipe 'summarize_meeting' inherits," in str(refusal)

    @pytest.mark.parametrize(
        ("inputs", "prompt"),
        [
            ('{ recording = "Audio" }', "Name this meeting from its title: $recording.title"),
            ('{ meeting = "Meeting" }', "Summarize the meeting titled $meeting.title"),
            ('{ meetings = "Meeting[]" }', "{% for item in meetings %}{{ item.title }}{% endfor %}"),
            ('{ recording = "Audio?" }', "{% if recording %}Name this meeting from its title: {{ recording.title }}{% endif %}"),
            ('{ recording = "Audio?" }', "{% if recording is defined %}Name this meeting from its title: {{ recording.title }}{% endif %}"),
            ('{ recording = "Audio?" }', "{{ recording.title if recording else 'No recording' }}"),
            ('{ recordings = "Audio[]" }', "{% for item in recordings %}{{ item.title }}{% endfor %}"),
            ('{ recordings = "Audio[]" }', "There are {{ recordings|length }} recordings."),
        ],
        ids=[
            "text-field-of-audio",
            "text-field-beside-audio",
            "text-field-through-loop-variable",
            "presence-guard-on-optional-audio",
            "defined-guard-on-optional-audio",
            "conditional-expression-guard",
            "loop-over-recordings-reading-titles",
            "count-of-recordings",
        ],
    )
    async def test_a_text_field_reached_through_an_audio_is_read(self, tmp_path: Path, inputs: str, prompt: str) -> None:
        bundle_path = _write_bundle(directory=tmp_path, content=_bundle(inputs=inputs, prompt=prompt))

        await validate_bundle(mthds_file_path=bundle_path, library_dirs=[tmp_path])

    @pytest.mark.parametrize(
        ("inputs", "prompt"),
        [
            ('{ payload = "Anything" }', "Summarize {{ payload['title'] }}"),
            ('{ payloads = "Anything[]" }', "{% for item in payloads %}{{ item.title }}{% endfor %}"),
            ('{ payloads = "Anything[]" }', "Summarize {{ payloads[0].title }}"),
        ],
        ids=["constant-subscript", "loop-variable", "constant-index"],
    )
    async def test_a_field_read_from_an_anything_input_loads(self, tmp_path: Path, inputs: str, prompt: str) -> None:
        """An Anything input has no structure class, so a field read from it reaches no Audio and the method loads."""
        bundle_path = _write_bundle(directory=tmp_path, content=_bundle(inputs=inputs, prompt=prompt))

        await validate_bundle(mthds_file_path=bundle_path, library_dirs=[tmp_path])
