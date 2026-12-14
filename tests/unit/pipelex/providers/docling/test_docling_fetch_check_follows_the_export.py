from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import httpx
import pytest

from pipelex.providers.docling.docling_extract_worker import DoclingExtractWorker
from pipelex.system.entry_file_reads import entry_file_url_digest
from pipelex.system.fetched_file_constraints import FetchedFileConstraint
from pipelex.tools.misc.fetched_file_checks import judging_fetched_files
from tests.unit.pipelex.tools.misc.served_response import served_response

if TYPE_CHECKING:
    from pytest_mock import MockerFixture

WORKER_MODULE = "pipelex.providers.docling.docling_extract_worker"
DOCS_LINK = "https://docs.google.com/document/d/abc_-1/edit"
EXPORT_URL = "https://docs.google.com/document/d/abc_-1/export?format=docx"
PNG_BYTES = Path("tests/data/images/logo-tiny.png").read_bytes()


class _RefusedFetchError(Exception):
    pass


def _make_worker(mocker: MockerFixture) -> DoclingExtractWorker:
    worker = object.__new__(DoclingExtractWorker)
    worker.inference_model = mocker.MagicMock()
    worker.docling_sdk = mocker.MagicMock()
    return worker


@pytest.mark.asyncio(loop_scope="class")
class TestDoclingFetchCheckFollowsTheExport:
    async def test_the_check_for_a_google_link_judges_its_export_download(self, mocker: MockerFixture) -> None:
        """The step's check knows the file by the link the value carried; Docling fetches the export address in its place."""
        requested_urls: list[str] = []

        def _serve(request: httpx.Request) -> httpx.Response:
            requested_urls.append(str(request.url))
            return served_response(content=PNG_BYTES, headers={"Content-Type": "image/png"})

        mocker.patch("pipelex.tools.misc.file_fetch_utils.SsrfGuardedTransport", return_value=httpx.MockTransport(_serve))
        convert = mocker.patch(f"{WORKER_MODULE}.asyncio.to_thread", new_callable=mocker.AsyncMock)
        checked: list[tuple[str, str | None]] = []

        constraint = FetchedFileConstraint(
            url_digest=entry_file_url_digest(url=DOCS_LINK),
            pipe_code="read_contract",
            slot_name="contract",
            mime_type_path="mime_type",
            formats=("docx",),
            concept_ref="native.Document",
            is_callers=True,
        )

        def _judge(*, constraint: FetchedFileConstraint, head: bytes, media_type: str | None) -> None:
            assert head == PNG_BYTES[: len(head)]
            checked.append((constraint.url_digest, media_type))
            msg = "the file at the link is in none of the slot's formats"
            raise _RefusedFetchError(msg)

        worker = _make_worker(mocker)
        with judging_fetched_files(constraints=(constraint,), judge=_judge), pytest.raises(_RefusedFetchError):
            await worker._extract_from_source(source_uri=DOCS_LINK)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        assert requested_urls == [EXPORT_URL]
        assert checked == [(entry_file_url_digest(url=DOCS_LINK), "image/png")]
        convert.assert_not_awaited()
