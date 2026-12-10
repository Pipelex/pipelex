"""A content of a concept refining a native one crosses into a leaf as its native class, at every boundary field typed so.

A concept that refines `Image` or `Audio` gets a content class generated for the run, registered nowhere but in the
run's library. Each test builds a leaf boundary model holding an instance of that class while the run's library is held,
encodes it with kajson, as the Temporal data converter does, tears the library down and decodes it where no class the
bundle built can be found by name: the value decodes, as an instance of the native class, with the same URL.
"""

from collections.abc import Generator
from contextlib import contextmanager
from typing import Any

import pytest
from kajson import kajson

from pipelex.cogt.content_generation.assignment_models import AudioConversionAssignment, TranscriptionAssignment
from pipelex.cogt.content_generation.cogt_run_params import CogtRunParams
from pipelex.cogt.templating.prompt_file_registrations import PromptFileRegistrations
from pipelex.cogt.transcription.transcription_job import TranscriptionJobParams
from pipelex.cogt.transcription.transcription_setting import TranscriptionSetting
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.interpreter_hub import get_concept_library, get_current_library_id_or_none, get_library_manager, scoped_current_library
from pipelex.libraries.concepts_libraries import CONCEPTS_LIBRARIES
from pipelex.mthds_parsing.parser import MthdsParser
from pipelex.runtime_hub import get_class_registry
from pipelex.system.job_metadata import JobMetadata, RunMetadata
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.tools.audio_conversion.audio_converter_protocol import AudioTarget, AudioTargetFormat
from pipelex.tools.audio_conversion.readable_audio import AudioConversionPurpose

_BUNDLE_MTHDS = """
domain = "native_boundary_tests"
description = "Reading captures and clips"

[concept.Capture]
description = "A screen capture"
refines = "Image"

[concept.Clip]
description = "A recorded clip"
refines = "Audio"
"""

_CAPTURE_CLASS_NAME = "native_boundary_tests__Capture"
_CLIP_CLASS_NAME = "native_boundary_tests__Clip"
_CAPTURE_URL = "pipelex-storage://org_abc/mt_1/run_9/inputs/capture.png"
_CLIP_URL = "pipelex-storage://org_abc/mt_1/run_9/inputs/clip.m4a"
_INPUTS: dict[str, Any] = {
    "capture": {"concept": "native_boundary_tests.Capture", "content": {"url": _CAPTURE_URL, "mime_type": "image/png"}},
    "clip": {"concept": "native_boundary_tests.Clip", "content": {"url": _CLIP_URL, "mime_type": "audio/mp4", "title": "Standup"}},
}


@contextmanager
def _run_library() -> Generator[WorkingMemory, None, None]:
    """The run's library, holding the bundle, current for the block and torn down after it, with the run's memory."""
    library_manager = get_library_manager()
    library_id, _ = library_manager.open_library()
    try:
        with scoped_current_library(library_id=library_id):
            library_manager.load_from_blueprints(
                library_id=library_id, blueprints=[MthdsParser.make_pipelex_bundle_blueprint(mthds_content=_BUNDLE_MTHDS)]
            )
            yield WorkingMemoryFactory.make_from_pipeline_inputs(_INPUTS, concept_provider=get_concept_library(), read_scope=None)
    finally:
        library_manager.teardown(library_id=library_id)


def _job_metadata() -> JobMetadata:
    return JobMetadata(run_metadata=RunMetadata(user_id="u", pipeline_run_id="run_9", storage_scope="run_9", read_scope=None))


def _refined_contents(memory: WorkingMemory) -> tuple[ImageContent, AudioContent]:
    """The capture and the clip, each an instance of the class its refining concept generated."""
    capture = memory.get_stuff(name="capture").content
    clip = memory.get_stuff(name="clip").content
    assert isinstance(capture, ImageContent)
    assert isinstance(clip, AudioContent)
    assert type(capture).__name__ == _CAPTURE_CLASS_NAME
    assert type(clip).__name__ == _CLIP_CLASS_NAME
    return capture, clip


def _assert_far_side() -> None:
    """The far side holds no library, and no class the run's bundle built."""
    assert get_current_library_id_or_none() is None
    assert get_class_registry().get_class(name=_CAPTURE_CLASS_NAME) is None
    assert get_class_registry().get_class(name=_CLIP_CLASS_NAME) is None


@pytest.fixture(autouse=True)
def released_concepts_libraries() -> Generator[None, None, None]:
    yield
    CONCEPTS_LIBRARIES.release_idle()


class TestNativeContentBoundaries:
    def test_a_prompt_s_refined_image_crosses_as_an_image(self) -> None:
        with _run_library() as memory:
            capture, _ = _refined_contents(memory)
            registrations = PromptFileRegistrations(images=[capture], image_registry_indices={"capture": 0})
            assert type(registrations.images[0]) is ImageContent
            encoded = kajson.dumps(registrations)

        _assert_far_side()
        assert _CAPTURE_CLASS_NAME not in encoded
        decoded = kajson.loads(encoded)
        assert isinstance(decoded, PromptFileRegistrations)
        assert type(decoded.images[0]) is ImageContent
        assert decoded.images[0].url == _CAPTURE_URL
        assert decoded.images[0].mime_type == "image/png"

    def test_a_transcription_s_refined_recording_crosses_as_an_audio(self) -> None:
        with _run_library() as memory:
            _, clip = _refined_contents(memory)
            assignment = TranscriptionAssignment(
                job_metadata=_job_metadata(),
                cogt_run_params=CogtRunParams(run_mode=PipeRunMode.DRY),
                audio=clip.model_copy(update={"public_url": "https://example.com/signed/clip.m4a"}),
                job_params=TranscriptionJobParams(),
                transcription_setting=TranscriptionSetting(model="h"),
            )
            assert type(assignment.audio) is AudioContent
            encoded = kajson.dumps(assignment)

        _assert_far_side()
        assert _CLIP_CLASS_NAME not in encoded
        decoded = kajson.loads(encoded)
        assert isinstance(decoded, TranscriptionAssignment)
        assert type(decoded.audio) is AudioContent
        assert decoded.audio.url == _CLIP_URL
        assert decoded.audio.title == "Standup"
        # The transcription's own rule still holds: the recording crosses without the public URL a caller chose.
        assert decoded.audio.public_url is None

    def test_an_audio_conversion_s_refined_recording_crosses_as_an_audio(self) -> None:
        with _run_library() as memory:
            _, clip = _refined_contents(memory)
            assignment = AudioConversionAssignment(
                job_metadata=_job_metadata(),
                cogt_run_params=CogtRunParams(run_mode=PipeRunMode.LIVE),
                audio=clip,
                source_format="m4a",
                target=AudioTarget.for_transcription(target_format=AudioTargetFormat.OGG),
                purpose=AudioConversionPurpose.MODEL_INPUT,
                input_name="clip",
            )
            assert type(assignment.audio) is AudioContent
            encoded = kajson.dumps(assignment)

        _assert_far_side()
        assert _CLIP_CLASS_NAME not in encoded
        decoded = kajson.loads(encoded)
        assert isinstance(decoded, AudioConversionAssignment)
        assert type(decoded.audio) is AudioContent
        assert decoded.audio.url == _CLIP_URL
        assert decoded.audio.mime_type == "audio/mp4"
