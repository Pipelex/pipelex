"""Documents print a few at a time, and one that waits for a slow file leaves its turn to another."""

import asyncio
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

import pytest
from pytest_mock import MockerFixture
from typing_extensions import override

from pipelex.cogt.content_generation import doc_gen_generate
from pipelex.cogt.content_generation.assignment_models import RenderDocumentAssignment
from pipelex.cogt.content_generation.cogt_run_params import CogtRunParams
from pipelex.cogt.content_generation.doc_gen_generate import RunRenderResources, render_document_and_store
from pipelex.cogt.doc_gen.doc_gen_format import DocGenFormat, DocGenSource
from pipelex.cogt.doc_gen.doc_gen_setting import DocGenSetting
from pipelex.cogt.doc_gen.doc_gen_worker_abstract import DocGenWorkerAbstract
from pipelex.cogt.doc_gen.doc_gen_worker_factory import DocGenWorkerFactory
from pipelex.cogt.doc_gen.document_composition import DocumentComposition
from pipelex.cogt.doc_gen.layout_tree import LayoutDocument
from pipelex.cogt.doc_gen.print_turns import PrintTurns
from pipelex.cogt.doc_gen.render_job import RenderedDocument, RenderJob, RenderResources
from pipelex.system.exceptions import WorkRefusedError
from pipelex.system.job_metadata import JobMetadata, RunMetadata
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.work_policy import WorkMeasure, WorkPlace
from pipelex.tools.storage.in_memory_storage_provider import InMemoryStorageProvider
from pipelex.tools.storage.storage_provider_abstract import StorageProviderAbstract
from pipelex.tools.uri.uri_bytes import UriBytes
from tests.helpers.recording_work_policy import recording_work_policy

WAIT_SECONDS = 10


class _ReadingEngine(DocGenWorkerAbstract):
    """An engine that reads the file its document's title names, when it names one, and keeps the order its prints ended in."""

    def __init__(self) -> None:  # pyright: ignore[reportMissingSuperCall] - the stub has no model
        self.ended: list[str] = []

    @override
    def render(self, *, job: RenderJob, resources: RenderResources) -> RenderedDocument:
        assert job.layout is not None
        title = job.layout.title
        if title.startswith("https://"):
            resources.load(uri=title, position="image 1 of the document")
        self.ended.append(title)
        return RenderedDocument(data=title.encode())


def _assignment(*, title: str, user_id: str) -> RenderDocumentAssignment:
    return RenderDocumentAssignment(
        job_metadata=JobMetadata(run_metadata=RunMetadata(user_id=user_id, pipeline_run_id="run_1", storage_scope="acme/run_1", read_scope=None)),
        cogt_run_params=CogtRunParams(run_mode=PipeRunMode.LIVE),
        composition=DocumentComposition(
            format=DocGenFormat.PDF,
            source=DocGenSource.LAYOUT,
            filename="report.pdf",
            title="Report",
            layout=LayoutDocument(title=title, blocks=[]),
        ),
        doc_gen_setting=DocGenSetting(model="reportlab-pdf"),
    )


async def _wait_until(condition: Callable[[], bool]) -> None:
    for _poll in range(WAIT_SECONDS * 100):
        if condition():
            return
        await asyncio.sleep(0.01)
    msg = "the condition never held"
    raise AssertionError(msg)


@pytest.mark.asyncio(loop_scope="class")
class TestDocGenPrintTurns:
    @pytest.fixture
    def engine(self, mocker: MockerFixture) -> _ReadingEngine:
        engine = _ReadingEngine()
        mocker.patch.object(DocGenWorkerFactory, "make_doc_gen_worker", return_value=engine)
        mocker.patch.object(doc_gen_generate, "_QUICK_READ_SECONDS", 0.01)
        mocker.patch.object(doc_gen_generate, "_PRINT_TURNS", PrintTurns(max_working=1))
        return engine

    @staticmethod
    async def _print(*, mocker: MockerFixture, title: str, user_id: str = "alice") -> None:
        generated_content_factory = mocker.MagicMock()
        generated_content_factory.storage_provider = InMemoryStorageProvider()
        generated_content_factory.make_document_content = mocker.AsyncMock()
        await render_document_and_store(_assignment(title=title, user_id=user_id), generated_content_factory=generated_content_factory)

    async def test_a_document_prints_while_another_waits_for_a_slow_file(self, mocker: MockerFixture, engine: _ReadingEngine) -> None:
        is_read, may_answer = asyncio.Event(), asyncio.Event()

        async def slow_answer(uri: str, *, storage_provider: StorageProviderAbstract, max_bytes: int | None) -> UriBytes:  # ruff: ignore[unused-function-argument]
            is_read.set()
            await may_answer.wait()
            return UriBytes(data=b"\x89PNG photo")

        mocker.patch.object(doc_gen_generate, "load_bytes_and_mime_type_from_any_uri", slow_answer)
        slow_print = asyncio.create_task(self._print(mocker=mocker, title="https://example.com/photo.png"))
        await asyncio.wait_for(is_read.wait(), timeout=WAIT_SECONDS)

        await asyncio.wait_for(self._print(mocker=mocker, title="Quick"), timeout=WAIT_SECONDS)
        may_answer.set()
        await asyncio.wait_for(slow_print, timeout=WAIT_SECONDS)

        assert engine.ended == ["Quick", "https://example.com/photo.png"]

    async def test_the_work_policy_is_told_how_many_prints_the_caller_has(self, mocker: MockerFixture, engine: _ReadingEngine) -> None:
        is_read, may_answer = asyncio.Event(), asyncio.Event()

        async def slow_answer(uri: str, *, storage_provider: StorageProviderAbstract, max_bytes: int | None) -> UriBytes:  # ruff: ignore[unused-function-argument]
            is_read.set()
            await may_answer.wait()
            return UriBytes(data=b"\x89PNG photo")

        mocker.patch.object(doc_gen_generate, "load_bytes_and_mime_type_from_any_uri", slow_answer)
        with recording_work_policy(limits={WorkPlace.DOCUMENT_PRINTS: 1}, limited_measure=WorkMeasure.ITEMS) as policy:
            slow_print = asyncio.create_task(self._print(mocker=mocker, title="https://example.com/photo.png"))
            await asyncio.wait_for(is_read.wait(), timeout=WAIT_SECONDS)
            with pytest.raises(WorkRefusedError):
                await self._print(mocker=mocker, title="Second")
            await self._print(mocker=mocker, title="Of another caller", user_id="bob")
            may_answer.set()
            await asyncio.wait_for(slow_print, timeout=WAIT_SECONDS)
            await self._print(mocker=mocker, title="Third")

        assert policy.amounts_at(place=WorkPlace.DOCUMENT_PRINTS, measure=WorkMeasure.ITEMS) == [1, 2, 1, 1]
        assert [request.caller_identity.user_id for request in policy.requests if request.caller_identity is not None] == [
            "alice", "alice", "alice", "bob", "alice", "alice"
        ]  # fmt: skip
        assert engine.ended == ["Of another caller", "https://example.com/photo.png", "Third"]

    async def test_a_document_nobody_waits_for_any_more_is_not_printed(self, mocker: MockerFixture, engine: _ReadingEngine) -> None:
        turns = PrintTurns(max_working=1)
        mocker.patch.object(doc_gen_generate, "_PRINT_TURNS", turns)

        def count_of(caller_id: str) -> int:
            with turns.asked_for(caller_id=caller_id) as probe:
                return probe.caller_print_count - 1

        submit = mocker.spy(doc_gen_generate._PRINT_EXECUTOR, "submit")  # ruff: ignore[private-member-access] # pyright: ignore[reportPrivateUsage]
        with turns.asked_for(caller_id="bob") as other_turn, turns.working(turn=other_turn):
            abandoned = asyncio.create_task(self._print(mocker=mocker, title="Abandoned"))
            await _wait_until(lambda: submit.call_count == 1)
            assert count_of("alice") == 1
            abandoned.cancel()
            with pytest.raises(asyncio.CancelledError):
                await abandoned
            await _wait_until(lambda: count_of("alice") == 0)

        await self._print(mocker=mocker, title="Next")
        assert engine.ended == ["Next"]

    async def test_a_print_is_counted_until_its_engine_ends(self, mocker: MockerFixture, engine: _ReadingEngine) -> None:
        """A caller that stops waiting leaves its engine working, which still counts among its prints."""
        is_rendering, may_end = threading.Event(), threading.Event()

        def render(**_kwargs: object) -> RenderedDocument:
            is_rendering.set()
            assert may_end.wait(WAIT_SECONDS)
            return RenderedDocument(data=b"done")

        mocker.patch.object(engine, "render", side_effect=render)
        with recording_work_policy() as policy:
            abandoned = asyncio.create_task(self._print(mocker=mocker, title="Abandoned"))
            await _wait_until(is_rendering.is_set)
            abandoned.cancel()
            with pytest.raises(asyncio.CancelledError):
                await abandoned
            second = asyncio.create_task(self._print(mocker=mocker, title="Second"))
            await _wait_until(lambda: len(policy.requests) == 2)
            may_end.set()
            await asyncio.wait_for(second, timeout=WAIT_SECONDS)

        assert policy.amounts_at(place=WorkPlace.DOCUMENT_PRINTS, measure=WorkMeasure.ITEMS) == [1, 2]

    async def test_the_wait_to_resume_is_no_part_of_the_time_the_reads_may_take(self, mocker: MockerFixture, engine: _ReadingEngine) -> None:
        assert engine.ended == []
        turns = PrintTurns(max_working=1)
        mocker.patch.object(doc_gen_generate, "_PRINT_TURNS", turns)

        async def slow_answer(uri: str, *, storage_provider: StorageProviderAbstract, max_bytes: int | None) -> UriBytes:  # ruff: ignore[unused-function-argument]
            await asyncio.sleep(0.05)
            return UriBytes(data=b"\x89PNG photo")

        mocker.patch.object(doc_gen_generate, "load_bytes_and_mime_type_from_any_uri", slow_answer)
        with turns.asked_for(caller_id="alice") as turn, turns.asked_for(caller_id="bob") as other_turn:
            resources = RunRenderResources(
                storage_provider=mocker.MagicMock(spec=StorageProviderAbstract),
                read_scope=None,
                loop=asyncio.get_running_loop(),
                reads_timeout_seconds=0.5,
                print_turn=turn,
            )
            with turns.working(turn=other_turn):
                first_read = asyncio.create_task(asyncio.to_thread(resources.load, uri="https://example.com/1.png", position="image 1"))
                await _wait_until(lambda: turns.nb_waiting == 1)
                await asyncio.sleep(0.6)
            await asyncio.wait_for(first_read, timeout=WAIT_SECONDS)

            await asyncio.to_thread(resources.load, uri="https://example.com/2.png", position="image 2")


class TestPrintTurns:
    def test_a_print_whose_file_came_goes_before_one_that_has_not_started(self) -> None:
        turns = PrintTurns(max_working=1)
        order: list[str] = []
        reads_begun, file_came, holder_may_end = threading.Event(), threading.Event(), threading.Event()
        holder_works = threading.Event()

        def print_reading() -> None:
            with turns.asked_for(caller_id=None) as turn, turns.working(turn=turn):
                with turns.reading(turn=turn):
                    reads_begun.set()
                    assert file_came.wait(WAIT_SECONDS)
                order.append("resumed")

        def print_holding() -> None:
            with turns.asked_for(caller_id=None) as turn, turns.working(turn=turn):
                holder_works.set()
                assert holder_may_end.wait(WAIT_SECONDS)

        def print_starting() -> None:
            with turns.asked_for(caller_id=None) as turn, turns.working(turn=turn):
                order.append("started")

        def wait_for_line(length: int) -> None:
            for _poll in range(WAIT_SECONDS * 100):
                if turns.nb_waiting == length:
                    return
                threading.Event().wait(0.01)
            msg = "the line never had that length"
            raise AssertionError(msg)

        with ThreadPoolExecutor(max_workers=3) as executor:
            reading = executor.submit(print_reading)
            assert reads_begun.wait(WAIT_SECONDS)
            holding = executor.submit(print_holding)
            assert holder_works.wait(WAIT_SECONDS)
            starting = executor.submit(print_starting)
            wait_for_line(1)
            file_came.set()
            wait_for_line(2)
            holder_may_end.set()
            for future in (reading, holding, starting):
                future.result(timeout=WAIT_SECONDS)

        assert order == ["resumed", "started"]
