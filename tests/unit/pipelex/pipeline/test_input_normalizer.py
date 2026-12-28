"""Unit tests for input_normalizer URL handling.

Regression coverage for the hosted-runner 500 (2026-06-11): a DocumentContent
with a blank url resolved as local path '', `Path('')` became `'.'`, and the
uncaught `IsADirectoryError` escaped as an InternalServerError. Both the blank
url and any unreadable local path must surface as the INPUT-domain
`PipelineInputContentError` (→ 422 at the API layer), never a sanitized 500.

Every message of the family is the operator's diagnostics: the caller reads its
code's sentence and the step to change its input. The unreadable-path arm's
message names the resolved path and the OSError subclass, which must never reach
the caller.
"""

import os
import sys
from pathlib import Path

import pytest
from mthds.protocol.problem.registry import CoreCode, ProblemDomain, StepKind
from pytest_mock import MockerFixture

from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.errors.problem import ProblemView
from pipelex.pipeline.exceptions import PipelineInputContentError, PipelineInputUrlInvalidError, PipelineInputUrlMissingError
from pipelex.pipeline.input_normalizer import prepare_file_inputs
from pipelex.tools.storage.storage_provider_abstract import StorageProviderAbstract
from pipelex.tools.uri.exceptions import UriContentTooLargeError


def _memory_with_document(url: str) -> WorkingMemory:
    stuff = StuffFactory.make_stuff(
        concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.DOCUMENT),
        content=DocumentContent(url=url),
        name="document",
    )
    return WorkingMemoryFactory.make_from_single_stuff(stuff)


def _memory_with_documents(urls: list[str]) -> WorkingMemory:
    stuff = StuffFactory.make_stuff(
        concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.DOCUMENT),
        content=ListContent[DocumentContent](items=[DocumentContent(url=url) for url in urls]),
        name="documents",
    )
    return WorkingMemoryFactory.make_from_single_stuff(stuff)


def _patch_storage_and_config(mocker: MockerFixture) -> None:
    mocker.patch(
        "pipelex.pipeline.input_normalizer.get_storage_provider",
        return_value=mocker.Mock(spec=StorageProviderAbstract),
    )
    mocker.patch(
        "pipelex.pipeline.input_normalizer.get_config",
        return_value=mocker.Mock(runtime=mocker.Mock(storage=mocker.Mock(is_upload_local_content_enabled=True))),
    )


@pytest.mark.asyncio(loop_scope="class")
class TestInputNormalizerUrlGuards:
    @pytest.mark.parametrize("bad_url", ["https://", "https://exa mple.com/file.pdf"])
    async def test_malformed_http_url_raises_an_input_error_the_caller_can_fix(self, mocker: MockerFixture, bad_url: str) -> None:
        """A malformed http(s) url is refused at shaping time as the caller's input to change; its message is the operator's."""
        _patch_storage_and_config(mocker)

        with pytest.raises(PipelineInputUrlInvalidError) as exc_info:
            await prepare_file_inputs(_memory_with_document(bad_url), storage_scope="test/scope", read_scope=None, is_relocation_enabled=True)

        caller = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert caller.code == CoreCode.INPUT_INVALID
        assert caller.next_step.kind == StepKind.CHANGE_INPUT
        assert "not a valid http(s) URL" in exc_info.value.message

    @pytest.mark.parametrize(
        ("memory", "expected_params"),
        [
            pytest.param(_memory_with_document(""), {"input": "document", "field": "document.url"}, id="blank_url_of_an_input"),
            pytest.param(_memory_with_document("https://"), {"input": "document", "field": "document.url"}, id="malformed_url_of_an_input"),
            pytest.param(
                _memory_with_documents(["https://example.com/a.pdf", " "]),
                {"input": "documents", "field": "documents[1].url"},
                id="blank_url_of_a_list_item",
            ),
            pytest.param(
                _memory_with_documents(["https://example.com/a.pdf", "https://"]),
                {"input": "documents", "field": "documents[1].url"},
                id="malformed_url_of_a_list_item",
            ),
        ],
    )
    async def test_a_url_refusal_names_the_root_input_and_the_full_path_to_its_url(
        self, mocker: MockerFixture, memory: WorkingMemory, expected_params: dict[str, str]
    ) -> None:
        """`input` is the root input's name and `field` the full path ending in `.url`, as every `input.invalid` refusal names them."""
        _patch_storage_and_config(mocker)

        with pytest.raises(PipelineInputContentError) as exc_info:
            await prepare_file_inputs(memory, storage_scope="test/scope", read_scope=None, is_relocation_enabled=True)

        caller = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert caller.code == CoreCode.INPUT_INVALID
        assert caller.params is not None
        assert caller.params.as_wire() == expected_params

    async def test_well_formed_http_url_passes_through_unchanged(self, mocker: MockerFixture) -> None:
        """A well-formed http(s) url is not fetched or probed at shaping time, and it becomes its own public_url."""
        _patch_storage_and_config(mocker)
        mock_get = mocker.patch("httpx.AsyncClient.get")

        memory = await prepare_file_inputs(
            _memory_with_document("https://example.com/file.pdf"), storage_scope="test/scope", read_scope=None, is_relocation_enabled=True
        )

        content = memory.get_stuff("document").content
        assert isinstance(content, DocumentContent)
        assert content.url == "https://example.com/file.pdf"
        assert content.public_url == "https://example.com/file.pdf"
        mock_get.assert_not_called()

    async def test_blank_url_is_the_caller_s_input_to_change(self, mocker: MockerFixture) -> None:
        """A caller who simply forgot a url is told it is its own input to change, never that the runtime failed."""
        _patch_storage_and_config(mocker)

        with pytest.raises(PipelineInputUrlMissingError) as exc_info:
            await prepare_file_inputs(_memory_with_document(""), storage_scope="test/scope", read_scope=None, is_relocation_enabled=True)

        caller = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert caller.code == CoreCode.INPUT_INVALID
        assert caller.domain == ProblemDomain.INPUT
        assert caller.next_step.kind == StepKind.CHANGE_INPUT
        assert "blank url" in exc_info.value.message

    async def test_unreadable_path_message_never_reaches_the_caller(self, mocker: MockerFixture, tmp_path: Path) -> None:
        """The unreadable-path message must NOT reach a caller: it is the operator's diagnostics alone.

        It names the resolved path and the OSError subclass that rejected it. Letting
        those through would answer "does this server-side path exist, and may the runner
        read it?" — ``PermissionError`` on an existing path reads differently from
        ``FileNotFoundError`` on one that does not — for any authenticated caller of a
        deployment that leaves ``is_upload_local_content_enabled`` on.
        """
        _patch_storage_and_config(mocker)
        missing_path = tmp_path / "nope.pdf"

        with pytest.raises(PipelineInputContentError) as exc_info:
            await prepare_file_inputs(
                _memory_with_document(str(missing_path)), storage_scope="test/scope", read_scope=None, is_relocation_enabled=True
            )

        operator = exc_info.value.to_problem(view=ProblemView.OPERATOR)
        assert operator.diagnostics is not None
        assert str(missing_path) in operator.diagnostics.message, "precondition: the raw message carries the path"
        caller_wire = str(exc_info.value.to_problem(view=ProblemView.CALLER).to_wire())
        assert str(missing_path) not in caller_wire
        assert "FileNotFoundError" not in caller_wire

    async def test_directory_path_raises_input_error(self, mocker: MockerFixture, tmp_path: Path) -> None:
        """A local path that IS a directory must be an input error, not an
        escaped IsADirectoryError (the '.'-as-url production failure mode).
        """
        _patch_storage_and_config(mocker)

        with pytest.raises(PipelineInputContentError, match="cannot be read"):
            await prepare_file_inputs(_memory_with_document(str(tmp_path)), storage_scope="test/scope", read_scope=None, is_relocation_enabled=True)

    async def test_path_with_null_byte_raises_input_error(self, mocker: MockerFixture, tmp_path: Path) -> None:
        """A NUL byte makes the path unusable: the read raises ValueError, not OSError, and it must still be an input error."""
        _patch_storage_and_config(mocker)

        with pytest.raises(PipelineInputContentError, match="cannot be read"):
            await prepare_file_inputs(
                _memory_with_document(f"{tmp_path}/a\x00b.pdf"), storage_scope="test/scope", read_scope=None, is_relocation_enabled=True
            )

    async def test_a_local_file_past_the_fetch_cap_is_refused_naming_the_input(self, mocker: MockerFixture, tmp_path: Path) -> None:
        """A local file is read whole to be stored, so it is held to `max_fetch_bytes`, as every reader of the stored copy is."""
        _patch_storage_and_config(mocker)
        mocker.patch("pipelex.pipeline.input_normalizer.fetch_max_bytes", return_value=10)
        file_path = tmp_path / "report.pdf"
        file_path.write_bytes(b"%PDF-1.7 a short report")

        with pytest.raises(UriContentTooLargeError) as exc_info:
            await prepare_file_inputs(_memory_with_document(str(file_path)), storage_scope="test/scope", read_scope=None, is_relocation_enabled=True)

        caller = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert caller.code == CoreCode.INPUT_TOO_LARGE
        assert caller.params is not None
        assert caller.params.as_wire() == {"input": "document", "limit": 10, "size": 23, "unit": "bytes"}

    @pytest.mark.skipif(sys.platform == "win32", reason="Windows has no null device in its file system")
    async def test_a_path_that_is_not_a_regular_file_raises_input_error(self, mocker: MockerFixture) -> None:
        _patch_storage_and_config(mocker)

        with pytest.raises(PipelineInputContentError, match="cannot be read"):
            await prepare_file_inputs(_memory_with_document(os.devnull), storage_scope="test/scope", read_scope=None, is_relocation_enabled=True)
