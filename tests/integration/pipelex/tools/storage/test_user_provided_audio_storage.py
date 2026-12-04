import base64
import io
import wave
from pathlib import Path

import pytest

from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.pipeline.input_normalizer import prepare_file_inputs
from pipelex.tools.storage.storage_provider_abstract import PIPELEX_STORAGE_SCHEME, StorageProviderAbstract


def _silent_wav_bytes() -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(8000)
        wav_file.writeframes(b"\x00\x00" * 800)
    return buffer.getvalue()


@pytest.mark.asyncio(loop_scope="class")
class TestUserProvidedAudioStorage:
    @pytest.mark.parametrize("declared_mime_type", ["audio/x-wav", "audio/mpeg"])
    async def test_an_audio_data_url_is_stored_under_its_sniffed_canonical_type(
        self, storage_provider_patched: StorageProviderAbstract, declared_mime_type: str
    ) -> None:
        """The sniffed container wins over the declared type, and is named by its canonical name."""
        wav_bytes = _silent_wav_bytes()
        audio = AudioContent(url=f"data:{declared_mime_type};base64,{base64.b64encode(wav_bytes).decode()}")
        stuff = StuffFactory.make_stuff(
            concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.AUDIO),
            content=audio,
            name="meeting_recording",
        )
        working_memory = WorkingMemoryFactory.make_from_single_stuff(stuff=stuff)

        normalized_memory = await prepare_file_inputs(working_memory, storage_scope="test/scope", read_scope=None, is_relocation_enabled=True)

        normalized = normalized_memory.get_stuff_as_audio(name="meeting_recording")
        assert normalized.url.startswith(PIPELEX_STORAGE_SCHEME)
        assert normalized.mime_type == "audio/wav"
        assert await storage_provider_patched.load(normalized.url) == wav_bytes

    async def test_a_list_of_local_audio_files_is_stored(self, storage_provider_patched: StorageProviderAbstract, tmp_path: Path) -> None:
        wav_bytes = _silent_wav_bytes()
        recording_paths = [tmp_path / "first.wav", tmp_path / "second.wav"]
        for recording_path in recording_paths:
            recording_path.write_bytes(wav_bytes)
        stuff = StuffFactory.make_stuff(
            concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.AUDIO),
            content=ListContent[AudioContent](items=[AudioContent(url=str(recording_path)) for recording_path in recording_paths]),
            name="recordings",
        )
        working_memory = WorkingMemoryFactory.make_from_single_stuff(stuff=stuff)

        normalized_memory = await prepare_file_inputs(working_memory, storage_scope="test/scope", read_scope=None, is_relocation_enabled=True)

        normalized_items = normalized_memory.get_stuff_as_list(name="recordings", item_type=AudioContent).items
        assert len(normalized_items) == 2
        for item in normalized_items:
            assert item.url.startswith(PIPELEX_STORAGE_SCHEME)
            assert item.mime_type == "audio/wav"
            assert await storage_provider_patched.load(item.url) == wav_bytes
