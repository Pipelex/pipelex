import pytest
from mthds.protocol.pipeline_inputs import StuffContentOrData

from pipelex.core.memory.exceptions import StructureValidationError
from pipelex.core.memory.input_shaper import InputShaper
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.exceptions import StuffFactoryError
from pipelex.core.stuffs.transcript_content import TranscriptContent, TranscriptSegmentContent
from pipelex.interpreter_hub import get_concept_library
from tests.unit.pipelex.core.memory.input_shaper.data import build_input_specs

RECORDING_URL = "https://example.com/meetings/board.m4a"
OTHER_RECORDING_URL = "https://example.com/meetings/harbour.wav"


class TestAudioInputs:
    def test_native_audio_is_a_file_concept(self):
        concept_library = get_concept_library()

        assert concept_library.is_file_concept(concept=concept_library.get_required_concept(concept_ref="native.Audio"))
        assert not concept_library.is_file_concept(concept=concept_library.get_required_concept(concept_ref="native.Transcript"))

    @pytest.mark.parametrize(
        "value",
        [RECORDING_URL, {"url": RECORDING_URL}, {"concept": "native.Audio", "content": {"url": RECORDING_URL}}],
        ids=["bare-url", "bare-object", "envelope"],
    )
    def test_an_audio_input_is_read_as_a_recording(self, value: StuffContentOrData):
        working_memory = InputShaper.shape(
            {"recording": value},
            input_specs=build_input_specs([("recording", "native.Audio", None)]),
            concept_provider=get_concept_library(),
            read_scope=None,
        )

        recording = working_memory.get_stuff("recording")
        assert recording.concept.concept_ref == "native.Audio"
        assert isinstance(recording.content, AudioContent)
        assert recording.content.url == RECORDING_URL

    def test_a_list_of_urls_is_a_list_of_recordings(self):
        working_memory = InputShaper.shape(
            {"recordings": [RECORDING_URL, OTHER_RECORDING_URL]},
            input_specs=build_input_specs([("recordings", "native.Audio", True)]),
            concept_provider=get_concept_library(),
            read_scope=None,
        )

        recordings = working_memory.get_stuff_as_list(name="recordings", item_type=AudioContent)
        assert [item.url for item in recordings.items] == [RECORDING_URL, OTHER_RECORDING_URL]

    def test_a_transcript_input_is_held_to_its_invariants(self):
        input_specs = build_input_specs([("transcript", "native.Transcript", None)])
        working_memory = InputShaper.shape(
            {"transcript": {"concept": "native.Transcript", "content": {"text": "Welcome aboard.", "segments": [{"text": "Welcome aboard."}]}}},
            input_specs=input_specs,
            concept_provider=get_concept_library(),
            read_scope=None,
        )
        assert isinstance(working_memory.get_stuff("transcript").content, TranscriptContent)

        with pytest.raises(StuffFactoryError, match=r"Stuff 'transcript' in the inputs"):
            InputShaper.shape(
                {"transcript": {"concept": "native.Transcript", "content": {"text": "Welcome aboard.", "segments": []}}},
                input_specs=input_specs,
                concept_provider=get_concept_library(),
                read_scope=None,
            )

    def test_a_bare_transcript_is_read_as_the_input_form_states_it(self):
        # The input form states a Transcript as a plain object over its pinned fields, with no envelope.
        working_memory = InputShaper.shape(
            {
                "transcript": {"text": "Welcome aboard.", "segments": [{"text": "Welcome aboard."}]},
                "segment": {"text": "Welcome aboard.", "speaker": "Captain"},
            },
            input_specs=build_input_specs([("transcript", "native.Transcript", None), ("segment", "native.TranscriptSegment", None)]),
            concept_provider=get_concept_library(),
            read_scope=None,
        )

        transcript = working_memory.get_stuff("transcript")
        assert isinstance(transcript.content, TranscriptContent)
        assert transcript.concept.concept_ref == "native.Transcript"
        assert isinstance(working_memory.get_stuff("segment").content, TranscriptSegmentContent)

    def test_a_bare_transcript_is_held_to_its_invariants(self):
        with pytest.raises(StructureValidationError):
            InputShaper.shape(
                {"transcript": {"text": "Welcome aboard.", "segments": []}},
                input_specs=build_input_specs([("transcript", "native.Transcript", None)]),
                concept_provider=get_concept_library(),
                read_scope=None,
            )
