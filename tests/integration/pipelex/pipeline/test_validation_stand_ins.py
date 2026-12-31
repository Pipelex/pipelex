"""A validation gives a step reading the text at an address the mock a declared input gets.

Each method here writes a value whose `url` names a note, and a later step reads the note. Every way to validate a method
is checked against a note on the disk, one in the storage and one at an http(s) address.
"""

import asyncio
from enum import StrEnum
from pathlib import Path

import pytest
from pytest_mock import MockerFixture, MockType

from pipelex.base_exceptions import PipelexError
from pipelex.core.method_trees import method_files
from pipelex.libraries.method_tree_listing import MethodTreeListing
from pipelex.pipe_run import dry_run_in_process
from pipelex.pipeline.direct_bundle_validator import DirectBundleValidator
from pipelex.pipeline.dry_run_pipeline import dry_run_pipeline
from pipelex.pipeline.ordered_run_setup import validate_ordered_method
from pipelex.pipeline.pipe_run_order import OrderedMethod
from pipelex.pipeline.pipeline_run_setup import make_pipe_run_order
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.pipeline.validate_bundle import validate_bundle
from pipelex.pipeline.validate_in_process import validate_bundles_in_process
from pipelex.pipeline.validation_report import PipelexValidationReport
from pipelex.runtime_hub import get_storage_provider
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.tools.storage import storage_provider_abstract
from pipelex.tools.uri import uri_bytes, uri_read_scope, uri_text

READ_SCOPE = "org_abc"
NOTE = "Water the plants on Monday."


class EntryPoint(StrEnum):
    IN_PROCESS = "in_process"
    DIRECT = "direct"
    ORDERED = "ordered"
    PROTOCOL = "protocol"
    BUNDLE_FILE = "bundle_file"
    METHOD_DIR = "method_dir"
    GRAPH = "graph"


class NotePlace(StrEnum):
    DISK = "disk"
    STORAGE = "storage"
    HTTP = "http"


def _method(*, url: str, concept: str = "Text", template: str = "Note: {{ note }}") -> str:
    return f"""
domain = "reading_notes"
description = "Point at a note, then read it"
main_pipe = "point_and_read"

[pipe.point_and_read]
type = "PipeSequence"
description = "Point at a note, then read it"
output = "Text"
steps = [
  {{ pipe = "point_at_note", result = "note" }},
  {{ pipe = "read_note", result = "read" }},
]

[pipe.point_at_note]
type = "PipeCompose"
description = "Name where the note is"
output = "{concept}"

[pipe.point_at_note.construct]
url = "{url}"

[pipe.read_note]
type = "PipeCompose"
description = "Read the note"
inputs = {{ note = "{concept}" }}
output = "Text"
template = "{template}"
"""


_ANOTHER_READING_SEQUENCE = """
[pipe.read_again]
type = "PipeSequence"
description = "Point at the note and read it, as a pipe of its own"
output = "Text"
steps = [
  { pipe = "point_at_note", result = "note" },
  { pipe = "read_note", result = "read" },
]
"""


async def _validate(*, entry_point: EntryPoint, mthds_content: str, tmp_path: Path) -> None:
    match entry_point:
        case EntryPoint.IN_PROCESS:
            await validate_bundles_in_process(mthds_contents=[mthds_content], read_scope=READ_SCOPE)
        case EntryPoint.DIRECT:
            verdict = await DirectBundleValidator().validate_bundles(
                mthds_contents=[mthds_content],
                mthds_sources=None,
                allow_signatures=False,
                library_dirs=None,
                caller_identity=None,
                graph_pipe_code=None,
                submitted_files=None,
                method_dir=None,
                methods_dirs=None,
                read_scope=READ_SCOPE,
                request_id=None,
                max_declared_item_count=None,
            )
            assert isinstance(verdict, PipelexValidationReport)
        case EntryPoint.ORDERED:
            order = make_pipe_run_order(
                pipeline_run_id="run_1",
                pipe_code=None,
                inputs=None,
                output_name=None,
                output_multiplicity=None,
                dynamic_output_concept_ref=None,
                pipe_run_mode=PipeRunMode.LIVE,
                user_id="user_1",
                storage_scope=f"{READ_SCOPE}/run_1",
                read_scope=READ_SCOPE,
                extras=None,
                method_id=None,
                method_address=None,
                capture_pipe_codes=None,
                max_declared_item_count=None,
                template_bindings=None,
                request_id=None,
                validated_runtime_version=None,
                max_loop_turns=None,
            )
            await validate_ordered_method(order=order, method=OrderedMethod(mthds_contents=[mthds_content]), tree_listing=MethodTreeListing())
        case EntryPoint.PROTOCOL:
            runner = PipelexMTHDSProtocol(storage_scope=f"{READ_SCOPE}/run_1", read_scope=READ_SCOPE, user_id="user_1")
            await runner.validate(mthds_contents=[mthds_content])
        case EntryPoint.BUNDLE_FILE:
            bundle_path = tmp_path / "reading_notes.mthds"
            bundle_path.write_text(mthds_content)
            await validate_bundle(mthds_file_path=bundle_path, read_scope=READ_SCOPE)
        case EntryPoint.METHOD_DIR:
            method_dir = tmp_path / "method"
            method_dir.mkdir(exist_ok=True)
            (method_dir / "reading_notes.mthds").write_text(mthds_content)
            await validate_bundle(method_dir=method_dir, read_scope=READ_SCOPE)
        case EntryPoint.GRAPH:
            await dry_run_pipeline([mthds_content])


@pytest.mark.asyncio(loop_scope="class")
class TestValidationStandIns:
    @pytest.fixture
    def read_spy(self, mocker: MockerFixture) -> MockType:
        """Counts the reads that reach the bytes at an address, an http(s) one being answered here."""
        mocker.patch.object(uri_bytes, "fetch_file_and_content_type_from_url_httpx", return_value=(NOTE.encode("utf-8"), "text/plain"))
        return mocker.spy(uri_bytes, "load_bytes_and_mime_type_from_any_uri")

    async def _note_url(self, *, place: NotePlace, tmp_path: Path, scope: str = READ_SCOPE) -> str:
        match place:
            case NotePlace.DISK:
                note_path = tmp_path / "note.txt"
                note_path.write_text(NOTE)
                return str(note_path)
            case NotePlace.STORAGE:
                return await get_storage_provider().store(data=NOTE.encode("utf-8"), key=f"{scope}/assets/note.txt")
            case NotePlace.HTTP:
                return "https://example.com/note.txt"

    @pytest.mark.parametrize("place", list(NotePlace))
    @pytest.mark.parametrize("entry_point", list(EntryPoint))
    async def test_a_step_reading_a_named_note_is_judged_on_a_stand_in(
        self, entry_point: EntryPoint, place: NotePlace, tmp_path: Path, read_spy: MockType
    ) -> None:
        url = await self._note_url(place=place, tmp_path=tmp_path)
        await _validate(entry_point=entry_point, mthds_content=_method(url=url), tmp_path=tmp_path)
        assert read_spy.await_count == 0

    @pytest.mark.parametrize("entry_point", list(EntryPoint))
    async def test_an_address_outside_the_read_scope_or_with_nothing_at_it_does_not_change_the_verdict(
        self, entry_point: EntryPoint, tmp_path: Path, read_spy: MockType
    ) -> None:
        for url in ("pipelex-storage://org_xyz/assets/note.txt", str(tmp_path / "no_such_note.txt")):
            await _validate(entry_point=entry_point, mthds_content=_method(url=url), tmp_path=tmp_path)
        assert read_spy.await_count == 0

    @pytest.mark.parametrize("entry_point", [entry_point for entry_point in EntryPoint if entry_point is not EntryPoint.GRAPH])
    async def test_the_dry_runs_carry_the_read_scope_of_the_host(
        self, entry_point: EntryPoint, tmp_path: Path, read_spy: MockType, mocker: MockerFixture
    ) -> None:
        """With the stand-ins taken out of the readers, each dry run works under the scope the host gave."""
        mocker.patch.object(method_files, "get_read_stand_ins", return_value=None)
        for reader in (uri_text, uri_read_scope):
            mocker.patch.object(reader, "get_read_stand_ins_for", return_value=None)
        for reader in (uri_bytes, storage_provider_abstract):
            mocker.patch.object(reader, "ensure_reads_not_stood_in")
        inside = await self._note_url(place=NotePlace.STORAGE, tmp_path=tmp_path)
        await _validate(entry_point=entry_point, mthds_content=_method(url=inside), tmp_path=tmp_path)
        assert read_spy.await_count > 0

        read_spy.reset_mock()
        outside = await self._note_url(place=NotePlace.STORAGE, tmp_path=tmp_path, scope="org_xyz")
        with pytest.raises(PipelexError, match="it names a stored file this run may not read"):
            await _validate(entry_point=entry_point, mthds_content=_method(url=outside), tmp_path=tmp_path)
        assert read_spy.await_count == 0

    async def test_the_graph_of_a_pipe_the_caller_names_is_drawn_on_stand_ins(self, mocker: MockerFixture, read_spy: MockType) -> None:
        spy = mocker.spy(dry_run_in_process, "dry_run_pipe_in_process")
        report = await validate_bundles_in_process(
            mthds_contents=[_method(url="notes/note.txt") + _ANOTHER_READING_SEQUENCE],
            graph_pipe_code="reading_notes.read_again",
            read_scope=READ_SCOPE,
        )
        assert report.graph_spec is not None
        assert read_spy.await_count == 0
        assert spy.await_args is not None
        assert spy.await_args.kwargs["read_scope"] == READ_SCOPE

    @pytest.mark.parametrize(
        ("concept", "template"),
        [
            ("Text", "{% for line in note.text.splitlines() %}{{ line }}{% endfor %}"),
            ("Html", "{{ note }}"),
            ("JSON", "{% for key, value in note.json_obj.items() %}{{ key }}: {{ value }}{% endfor %}"),
        ],
    )
    async def test_each_kind_of_value_gets_a_text_its_reader_accepts(self, concept: str, template: str, read_spy: MockType) -> None:
        await validate_bundles_in_process(mthds_contents=[_method(url="notes/note", concept=concept, template=template)])
        assert read_spy.await_count == 0

    async def test_a_run_beside_validations_reads_its_address(self, tmp_path: Path, read_spy: MockType) -> None:
        url = await self._note_url(place=NotePlace.DISK, tmp_path=tmp_path)
        mthds_content = _method(url=url)

        async def run(*, pipe_run_mode: PipeRunMode) -> str:
            result = await PipelexMTHDSProtocol(pipe_run_mode=pipe_run_mode).execute(mthds_contents=[mthds_content])
            return result.pipe_output.main_stuff_as_str

        async def validate() -> str:
            await validate_bundles_in_process(mthds_contents=[mthds_content])
            return ""

        outputs = await asyncio.gather(validate(), run(pipe_run_mode=PipeRunMode.LIVE), validate(), run(pipe_run_mode=PipeRunMode.LIVE), validate())
        assert outputs == ["", f"Note: {NOTE}", "", f"Note: {NOTE}", ""]
        assert read_spy.await_count == 2

    async def test_a_dry_run_on_given_inputs_reads_the_address_it_was_given(self, tmp_path: Path, read_spy: MockType) -> None:
        url = await self._note_url(place=NotePlace.STORAGE, tmp_path=tmp_path)
        runner = PipelexMTHDSProtocol(pipe_run_mode=PipeRunMode.DRY)
        await runner.execute(pipe_code="read_note", mthds_contents=[_method(url=url)], inputs={"note": {"concept": "Text", "content": {"url": url}}})
        assert read_spy.await_count == 1
