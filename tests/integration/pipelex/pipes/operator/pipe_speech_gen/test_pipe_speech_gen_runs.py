from typing import Any

import pytest
from mthds.protocol.problem.registry import CoreCode

from pipelex.cogt.content_generation.dry_run_factory import DryRunFactory
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.errors.problem import ProblemView
from pipelex.pipeline.exceptions import PipelineExecutionError
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.system.pipe_run_mode import PipeRunMode
from tests.integration.pipelex.fixtures.audio_fixtures import SPEECH_GEN_MODEL, StubAudioPlugin


def _bundle(*, model: str, inputs: str = '{ summary = "Text", title = "Text" }', text: str = "Summary of $title. $summary", extra: str = "") -> str:
    return f"""
domain      = "harbour_minutes"
description = "Read the harbour board's minutes aloud"

[pipe.read_summary_aloud]
type        = "PipeSpeechGen"
description = "Read a meeting summary aloud"
inputs      = {inputs}
output      = "Audio"
text        = "{text}"
model       = {model}
{extra}
"""


async def _run(*, bundle: str, run_mode: PipeRunMode, inputs: dict[str, Any]) -> Any:
    protocol = PipelexMTHDSProtocol(pipe_run_mode=run_mode)
    return await protocol.execute(pipe_code="read_summary_aloud", mthds_contents=[bundle], inputs=inputs)


_INPUTS: dict[str, Any] = {"summary": "The quay reopens on Monday.", "title": "Harbour board"}


@pytest.mark.asyncio(loop_scope="class")
class TestPipeSpeechGenRuns:
    async def test_a_dry_run_needs_no_model_hooked_up(self) -> None:
        """The deck's preset names a model no backend of this boot serves, and the dry run mocks the speech of the rendered text."""
        result = await _run(
            bundle=_bundle(model='"$speech-narration"', extra='speed = 0.9\noutput_format = "mp3"\noutput_filename = "{{ title }} - summary"'),
            run_mode=PipeRunMode.DRY,
            inputs=_INPUTS,
        )

        audio = result.pipe_output.main_stuff.content
        assert isinstance(audio, AudioContent)
        assert audio.url == DryRunFactory.generate_mock_audio_url()
        assert audio.source_text == "Summary of Harbour board. The quay reopens on Monday."
        assert audio.filename is not None
        assert audio.filename.startswith("Harbour board - summary")

    async def test_a_live_run_speaks_through_the_plugin_s_model_with_its_setting_s_voice(self, stub_audio_plugin: StubAudioPlugin) -> None:
        """The inline setting's voice and pace reach the worker, the step's speed overriding the setting's, and the audio is stored."""
        result = await _run(
            bundle=_bundle(
                model=f'{{ model = "{SPEECH_GEN_MODEL}", voice = "fr-FR-DeniseNeural", speed = 0.8 }}', extra='speed = 1.2\noutput_format = "wav"'
            ),
            run_mode=PipeRunMode.LIVE,
            inputs=_INPUTS,
        )

        audio = result.pipe_output.main_stuff.content
        assert isinstance(audio, AudioContent)
        assert audio.source_text == "Summary of Harbour board. The quay reopens on Monday."
        assert audio.mime_type == "audio/wav"
        (job,) = stub_audio_plugin.speech_gen_jobs
        assert job.text == "Summary of Harbour board. The quay reopens on Monday."
        assert (job.job_params.voice, job.job_params.speed, job.job_params.output_format) == ("fr-FR-DeniseNeural", 1.2, "wav")

    async def test_the_text_renders_its_inputs_as_plain_text_with_no_tags(self, stub_audio_plugin: StubAudioPlugin) -> None:
        await _run(
            bundle=_bundle(model=f'"{SPEECH_GEN_MODEL}"', inputs='{ summary = "Text" }', text="@summary"),
            run_mode=PipeRunMode.LIVE,
            inputs={"summary": _INPUTS["summary"]},
        )

        (job,) = stub_audio_plugin.speech_gen_jobs
        assert job.text == "The quay reopens on Monday."

    @pytest.mark.parametrize("run_mode", [PipeRunMode.LIVE, PipeRunMode.DRY])
    async def test_a_text_longer_than_the_model_takes_is_refused_before_the_call(
        self, stub_audio_plugin: StubAudioPlugin, run_mode: PipeRunMode
    ) -> None:
        """The served model takes 200 characters, and the rendered text, its literal words included, holds more."""
        long_summary = "The quay reopens on Monday. " * 8
        with pytest.raises(PipelineExecutionError) as raised:
            await _run(bundle=_bundle(model=f'"{SPEECH_GEN_MODEL}"'), run_mode=run_mode, inputs=_INPUTS | {"summary": long_summary})

        problem = raised.value.to_problem(view=ProblemView.CALLER)
        assert problem.code == CoreCode.PIPE_PROMPT_TOO_LONG
        assert problem.params is not None
        rendered_length = len(f"Summary of Harbour board. {long_summary}")
        assert problem.params.as_wire() == {"pipe": "read_summary_aloud", "part": "speech_text", "size": rendered_length, "limit": 200}
        assert stub_audio_plugin.speech_gen_jobs == []

    async def test_a_text_rendering_empty_is_refused_before_the_call(self, stub_audio_plugin: StubAudioPlugin) -> None:
        """An optional input absent from the run renders nothing, and nothing is left to speak."""
        with pytest.raises(PipelineExecutionError) as raised:
            await _run(
                bundle=_bundle(model=f'"{SPEECH_GEN_MODEL}"', inputs='{ note = "Text?" }', text="@?note"), run_mode=PipeRunMode.LIVE, inputs={}
            )

        problem = raised.value.to_problem(view=ProblemView.CALLER)
        assert problem.code == CoreCode.PIPE_PROMPT_EMPTY
        assert problem.params is not None
        assert problem.params.as_wire() == {"pipe": "read_summary_aloud", "part": "speech_text"}
        assert stub_audio_plugin.speech_gen_jobs == []
