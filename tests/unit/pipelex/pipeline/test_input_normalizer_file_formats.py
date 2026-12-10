"""Run setup refuses a file input in none of its site's file formats, once its bytes are read (spec: mthds-format.md,
"File Formats"): the type the read decides is judged, a declaration alone never refuses a file the setup did not read, and
the refusal is `input.invalid` naming the file by the path to its `mime_type`.
"""

import base64
from pathlib import Path

import pytest
from pytest_mock import MockerFixture

from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.file_format_sites import FileFormatSites
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.pipeline.exceptions import PipelineInputFileFormatError
from pipelex.pipeline.input_normalizer import prepare_file_inputs
from pipelex.tools.storage.local_storage_provider import LocalStorageProvider
from pipelex.tools.storage.storage_provider_abstract import StoredData

PDF_BYTES = Path("tests/data/documents/solar_system.pdf").read_bytes()
PNG_BYTES = Path("tests/data/images/logo-tiny.png").read_bytes()
MARKDOWN_BYTES = Path("tests/data/documents/Reading-List.md").read_bytes()
STORAGE_SCOPE = "test/scope"


def _memory(*, name: str, content: StuffContent, native: NativeConceptCode) -> WorkingMemory:
    memory = WorkingMemoryFactory.make_empty()
    memory.add_new_stuff(
        name=name,
        stuff=StuffFactory.make_stuff(concept=ConceptFactory.make_native_concept(native_concept_code=native), content=content, name=name),
    )
    return memory


def _sites(*, name: str, formats: list[str]) -> dict[str, FileFormatSites]:
    return {name: FileFormatSites(root_formats=formats, root_fields=None)}


def _data_url(*, mime_type: str, raw_bytes: bytes) -> str:
    return f"data:{mime_type};base64,{base64.b64encode(raw_bytes).decode('ascii')}"


@pytest.fixture
def storage(mocker: MockerFixture, tmp_path: Path) -> LocalStorageProvider:
    provider = LocalStorageProvider(root_path=tmp_path / "storage")
    mocker.patch("pipelex.pipeline.input_normalizer.get_storage_provider", return_value=provider)
    return provider


@pytest.mark.asyncio(loop_scope="class")
class TestInputNormalizerFileFormats:
    @pytest.mark.parametrize(
        ("content", "sites"),
        [
            pytest.param(
                DocumentContent(url=_data_url(mime_type="application/pdf", raw_bytes=PDF_BYTES)),
                _sites(name="contract", formats=["pdf"]),
                id="header-names-the-format",
            ),
            pytest.param(
                DocumentContent(url=_data_url(mime_type="application/octet-stream", raw_bytes=PDF_BYTES)),
                _sites(name="contract", formats=["pdf"]),
                id="octet-stream-read-from-the-bytes",
            ),
            pytest.param(
                DocumentContent(url="https://example.com/contract", mime_type="image/png"),
                _sites(name="contract", formats=["pdf"]),
                id="address-judged-by-the-step-that-fetches-it-not-at-setup",
            ),
            pytest.param(
                DocumentContent(url=_data_url(mime_type="image/png", raw_bytes=PNG_BYTES)),
                {"contract": FileFormatSites(root_formats=None, root_fields=None)},
                id="site-with-no-formats-checks-nothing",
            ),
        ],
    )
    async def test_a_file_the_setup_does_not_refuse(
        self,
        storage: LocalStorageProvider,  # ruff: ignore[unused-method-argument]
        content: DocumentContent,
        sites: dict[str, FileFormatSites],
    ):
        """A header naming the format decides it; `application/octet-stream` names none, so the bytes decide. An address
        is not fetched at setup, so its declaration alone never refuses it there: the step that fetches it judges it. A
        site with no formats checks nothing.
        """
        memory = _memory(name="contract", content=content, native=NativeConceptCode.DOCUMENT)
        await prepare_file_inputs(memory, storage_scope=STORAGE_SCOPE, read_scope=None, is_relocation_enabled=False, file_format_sites=sites)

    async def test_a_file_outside_its_site_formats_is_refused_naming_its_mime_type(self, storage: LocalStorageProvider):  # ruff: ignore[unused-method-argument]
        memory = _memory(
            name="contract", content=DocumentContent(url=_data_url(mime_type="image/png", raw_bytes=PNG_BYTES)), native=NativeConceptCode.DOCUMENT
        )
        with pytest.raises(PipelineInputFileFormatError) as raised:
            await prepare_file_inputs(
                memory,
                storage_scope=STORAGE_SCOPE,
                read_scope=None,
                is_relocation_enabled=False,
                file_format_sites=_sites(name="contract", formats=["pdf"]),
            )
        assert raised.value.own_error_code == "input.invalid"
        assert raised.value.problem_params() == {"input": "contract", "field": "mime_type"}

    async def test_an_item_of_a_plural_input_is_named_by_mime_type_alone(self, storage: LocalStorageProvider):  # ruff: ignore[unused-method-argument]
        items = [
            DocumentContent(url=_data_url(mime_type="application/pdf", raw_bytes=PDF_BYTES)),
            DocumentContent(url=_data_url(mime_type="image/png", raw_bytes=PNG_BYTES)),
        ]
        memory = _memory(name="contracts", content=ListContent[DocumentContent](items=items), native=NativeConceptCode.DOCUMENT)
        with pytest.raises(PipelineInputFileFormatError) as raised:
            await prepare_file_inputs(
                memory,
                storage_scope=STORAGE_SCOPE,
                read_scope=None,
                is_relocation_enabled=False,
                file_format_sites=_sites(name="contracts", formats=["pdf"]),
            )
        assert raised.value.problem_params() == {"input": "contracts", "field": "mime_type"}

    async def test_a_file_still_unknown_once_read_is_refused(self, storage: LocalStorageProvider):  # ruff: ignore[unused-method-argument]
        memory = _memory(
            name="contract",
            content=DocumentContent(url=_data_url(mime_type="application/octet-stream", raw_bytes=b"no signature here")),
            native=NativeConceptCode.DOCUMENT,
        )
        with pytest.raises(PipelineInputFileFormatError, match="leave unknown"):
            await prepare_file_inputs(
                memory,
                storage_scope=STORAGE_SCOPE,
                read_scope=None,
                is_relocation_enabled=False,
                file_format_sites=_sites(name="contract", formats=["pdf"]),
            )

    async def test_a_declared_codec_name_is_in_no_format_when_the_bytes_say_nothing(self, storage: LocalStorageProvider, tmp_path: Path):  # ruff: ignore[unused-method-argument]
        """Pipelex reads a declared `audio/opus` as `audio/ogg` to identify a recording; the format check reads it as written."""
        recording = tmp_path / "voice"
        recording.write_bytes(b"\x00" * 64)
        memory = _memory(name="voice", content=AudioContent(url=str(recording), mime_type="audio/opus"), native=NativeConceptCode.AUDIO)
        with pytest.raises(PipelineInputFileFormatError):
            await prepare_file_inputs(
                memory,
                storage_scope=STORAGE_SCOPE,
                read_scope=None,
                is_relocation_enabled=False,
                file_format_sites=_sites(name="voice", formats=["ogg"]),
            )

    @pytest.mark.parametrize(
        ("raw_bytes", "key", "declared_mime_type", "recorded_mime_type", "formats", "is_refused"),
        [
            pytest.param(PNG_BYTES, "contract.bin", None, "application/pdf", ["pdf"], True, id="png-bytes-recorded-as-pdf-are-a-png"),
            pytest.param(PNG_BYTES, "contract.bin", None, None, ["pdf"], True, id="no-recorded-type-the-bytes-decide"),
            pytest.param(MARKDOWN_BYTES, "notes.md", "text/markdown", "text/plain", ["md"], False, id="md-uploaded-as-text-plain-declared-markdown"),
            pytest.param(MARKDOWN_BYTES, "notes.md", None, "text/plain", ["md"], True, id="md-uploaded-as-text-plain-declared-nothing-is-a-txt"),
            pytest.param(MARKDOWN_BYTES, "notes.md", None, None, ["md"], False, id="no-type-anywhere-the-name-decides"),
        ],
    )
    async def test_a_stored_file_is_judged_on_its_bytes_then_the_declarations_then_its_name(
        self,
        storage: LocalStorageProvider,
        mocker: MockerFixture,
        raw_bytes: bytes,
        key: str,
        declared_mime_type: str | None,
        recorded_mime_type: str | None,
        formats: list[str],
        is_refused: bool,
    ):
        """The type a stored object's provider recorded is what whoever stored it declared, never what the read learns
        from the bytes: it ranks as a declaration, after the value's own. PNG bytes recorded as a PDF are a PNG; a
        Markdown note uploaded as `text/plain` is the Markdown its value declares, or, declaring nothing, the plain text its
        uploader declared; the name it is stored under decides only when no type is declared anywhere.
        """
        uri = await storage.store(data=raw_bytes, key=f"test/scope/uploads/{key}")
        mocker.patch.object(storage, "load_head_with_metadata", return_value=StoredData(data=raw_bytes[:64], mime_type=recorded_mime_type))
        memory = _memory(name="contract", content=DocumentContent(url=uri, mime_type=declared_mime_type), native=NativeConceptCode.DOCUMENT)
        if is_refused:
            with pytest.raises(PipelineInputFileFormatError):
                await prepare_file_inputs(
                    memory,
                    storage_scope=STORAGE_SCOPE,
                    read_scope=None,
                    is_relocation_enabled=False,
                    file_format_sites=_sites(name="contract", formats=formats),
                )
        else:
            await prepare_file_inputs(
                memory,
                storage_scope=STORAGE_SCOPE,
                read_scope=None,
                is_relocation_enabled=False,
                file_format_sites=_sites(name="contract", formats=formats),
            )
