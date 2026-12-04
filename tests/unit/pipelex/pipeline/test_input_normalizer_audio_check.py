"""Run setup refuses an Audio input whose file is not a recording, whatever will consume it.

The check needs no model: an Audio holding a PDF is wrong for every consumer. It fires only on a positive
identification: bytes no sniffer recognises keep the type the caller declared, for the consumer to judge.
"""

import base64
import io
import re
import struct
import zipfile
from pathlib import Path

import pytest
from pytest_mock import MockerFixture

from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.pipeline.exceptions import PipelineInputNotAnAudioError
from pipelex.pipeline.input_normalizer import prepare_file_inputs
from pipelex.tools.storage.local_storage_provider import LocalStorageProvider

PDF_BYTES = Path("tests/data/documents/solar_system.pdf").read_bytes()
PNG_BYTES = Path("tests/data/images/logo-tiny.png").read_bytes()
WAV_BYTES = b"RIFF" + struct.pack("<I", 36) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, 8000, 16000, 2, 16) + b"data" + struct.pack("<I", 0)
STORAGE_SCOPE = "test/scope"


def _memory(*, name: str, content: AudioContent) -> WorkingMemory:
    memory = WorkingMemoryFactory.make_empty()
    memory.add_new_stuff(
        name=name,
        stuff=StuffFactory.make_stuff(
            concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.AUDIO), content=content, name=name
        ),
    )
    return memory


def _data_url(*, mime_type: str, raw_bytes: bytes) -> str:
    return f"data:{mime_type};base64,{base64.b64encode(raw_bytes).decode('ascii')}"


@pytest.fixture
def storage(mocker: MockerFixture, tmp_path: Path) -> LocalStorageProvider:
    """A real local storage provider, installed where the normalizer looks it up, with local uploads enabled."""
    provider = LocalStorageProvider(root_path=tmp_path / "storage")
    mocker.patch("pipelex.pipeline.input_normalizer.get_storage_provider", return_value=provider)
    mocker.patch(
        "pipelex.pipeline.input_normalizer.get_config",
        return_value=mocker.Mock(runtime=mocker.Mock(storage=mocker.Mock(is_upload_local_content_enabled=True))),
    )
    return provider


@pytest.mark.asyncio(loop_scope="class")
class TestInputNormalizerAudioCheck:
    @pytest.mark.parametrize("is_relocation_enabled", [True, False])
    async def test_a_pdf_given_to_an_audio_input_is_refused_naming_the_input(
        self,
        storage: LocalStorageProvider,  # ruff: ignore[unused-method-argument]
        is_relocation_enabled: bool,
    ):
        memory = _memory(name="recording", content=AudioContent(url=_data_url(mime_type="audio/wav", raw_bytes=PDF_BYTES)))

        with pytest.raises(PipelineInputNotAnAudioError) as exc_info:
            await prepare_file_inputs(memory, storage_scope=STORAGE_SCOPE, read_scope=None, is_relocation_enabled=is_relocation_enabled)

        assert str(exc_info.value) == (
            "Input 'recording' expects a recording, but the file is a PDF document (.pdf). Give an audio file such as WAV, MP3 or M4A."
        )

    async def test_a_stored_image_given_to_an_audio_input_is_refused(self, storage: LocalStorageProvider):
        uri = await storage.store(data=PNG_BYTES, key="org/uploads/call.wav")

        with pytest.raises(PipelineInputNotAnAudioError, match=re.escape("Input 'call' expects a recording, but the file is an image (image/png).")):
            await prepare_file_inputs(
                _memory(name="call", content=AudioContent(url=uri)), storage_scope=STORAGE_SCOPE, read_scope=None, is_relocation_enabled=True
            )

    @pytest.mark.parametrize("declared_mime_type", ["application/octet-stream", "audio/mpeg"])
    async def test_a_bare_zip_given_to_an_audio_input_is_refused_whatever_its_declared_type(
        self,
        storage: LocalStorageProvider,  # ruff: ignore[unused-method-argument]
        declared_mime_type: str,
    ):
        """A zip whose precise format stays unknown is still no recording, as it is no image."""
        zip_buffer = io.BytesIO()
        with zipfile.ZipFile(zip_buffer, "w") as zip_file:
            zip_file.writestr("hello.txt", "hello world")
        memory = _memory(name="recording", content=AudioContent(url=_data_url(mime_type=declared_mime_type, raw_bytes=zip_buffer.getvalue())))

        with pytest.raises(PipelineInputNotAnAudioError, match=re.escape("Input 'recording' expects a recording, but the file is")):
            await prepare_file_inputs(memory, storage_scope=STORAGE_SCOPE, read_scope=None, is_relocation_enabled=False)

    async def test_a_wav_recording_is_accepted_under_its_canonical_name(self, storage: LocalStorageProvider):  # ruff: ignore[unused-method-argument]
        memory = _memory(name="recording", content=AudioContent(url=_data_url(mime_type="audio/x-wav", raw_bytes=WAV_BYTES)))

        await prepare_file_inputs(memory, storage_scope=STORAGE_SCOPE, read_scope=None, is_relocation_enabled=False)

        assert memory.get_stuff(name="recording").content_as(AudioContent).mime_type == "audio/wav"

    async def test_bytes_no_sniffer_identifies_keep_the_declared_type(self, storage: LocalStorageProvider):  # ruff: ignore[unused-method-argument]
        memory = _memory(
            name="recording", content=AudioContent(url=_data_url(mime_type="audio/mpeg", raw_bytes=b"\x00\x01\x02 not a known container"))
        )

        await prepare_file_inputs(memory, storage_scope=STORAGE_SCOPE, read_scope=None, is_relocation_enabled=False)

        assert memory.get_stuff(name="recording").content_as(AudioContent).mime_type == "audio/mpeg"
