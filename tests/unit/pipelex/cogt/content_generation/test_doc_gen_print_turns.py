"""Documents print a few at a time, and one that waits for a slow file leaves its turn to another."""

import asyncio
import gc
import threading
import weakref
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

import pytest
from pytest_mock import MockerFixture
from typing_extensions import override

from pipelex.cogt.content_generation import doc_gen_generate
from pipelex.cogt.content_generation.assignment_models import RenderDocumentAssignment
from pipelex.cogt.content_generation.cogt_run_params import CogtRunParams
from pipelex.cogt.content_generation.doc_gen_generate import RunRenderResources, TemplateFileForPrint, render_document_and_store
from pipelex.cogt.doc_gen.doc_gen_format import DocGenFormat, DocGenSource
from pipelex.cogt.doc_gen.doc_gen_setting import DocGenSetting
from pipelex.cogt.doc_gen.doc_gen_worker_abstract import DocGenWorkerAbstract
from pipelex.cogt.doc_gen.doc_gen_worker_factory import DocGenWorkerFactory
from pipelex.cogt.doc_gen.document_composition import DocumentComposition
from pipelex.cogt.doc_gen.layout_tree import ImageBlock, LayoutDocument
from pipelex.cogt.doc_gen.print_turns import PrintThreads, PrintTurns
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
PHOTO_URL = "https://example.com/photo.png"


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


def _assignment(*, title: str, user_id: str, image_url: str | None) -> RenderDocumentAssignment:
    return RenderDocumentAssignment(
        job_metadata=JobMetadata(run_metadata=RunMetadata(user_id=user_id, pipeline_run_id="run_1", storage_scope="acme/run_1", read_scope=None)),
        cogt_run_params=CogtRunParams(run_mode=PipeRunMode.LIVE),
        composition=DocumentComposition(
            format=DocGenFormat.PDF,
            source=DocGenSource.LAYOUT,
            filename="report.pdf",
            title="Report",
            layout=LayoutDocument(title=title, blocks=[] if image_url is None else [ImageBlock(url=image_url, caption=None)]),
        ),
        doc_gen_setting=DocGenSetting(model="reportlab-pdf"),
    )


def _render_job_without_template(*, composition: DocumentComposition, read_template: TemplateFileForPrint) -> RenderJob:  # ruff: ignore[unused-function-argument]
    return composition.make_render_job(html=None, template=None)


async def _wait_until(condition: Callable[[], bool]) -> None:
    for _poll in range(WAIT_SECONDS * 100):
        if condition():
            return
        await asyncio.sleep(0.01)
    msg = "the condition never held"
    raise AssertionError(msg)


def _wait_for_line(*, turns: PrintTurns, length: int) -> None:
    for _poll in range(WAIT_SECONDS * 100):
        if turns.nb_waiting == length:
            return
        threading.Event().wait(0.01)
    msg = "the line never had that length"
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
    async def _print(*, mocker: MockerFixture, title: str, user_id: str = "alice", image_url: str | None = None) -> None:
        generated_content_factory = mocker.MagicMock()
        generated_content_factory.storage_provider = InMemoryStorageProvider()
        generated_content_factory.make_document_content = mocker.AsyncMock()
        await render_document_and_store(
            _assignment(title=title, user_id=user_id, image_url=image_url), generated_content_factory=generated_content_factory
        )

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
            "alice", "alice", "alice", "bob", "alice", "alice", "alice"
        ]  # fmt: skip
        assert engine.ended == ["Of another caller", "https://example.com/photo.png", "Third"]

    async def test_the_work_policy_is_asked_about_the_files_all_the_prints_of_a_caller_hold(
        self, mocker: MockerFixture, engine: _ReadingEngine
    ) -> None:
        """The images of a layout are read before the print has its turn, so those of the prints that wait are held together."""
        turns = PrintTurns(max_working=1)
        mocker.patch.object(doc_gen_generate, "_PRINT_TURNS", turns)
        photo = b"\x89PNG photo"
        mocker.patch.object(doc_gen_generate, "load_bytes_and_mime_type_from_any_uri", mocker.AsyncMock(return_value=UriBytes(data=photo)))

        def held_by(caller_id: str) -> int:
            return turns.caller_file_bytes(caller_id=caller_id)

        with recording_work_policy(limits={WorkPlace.DOCUMENT_PRINTS: 2 * len(photo)}, limited_measure=WorkMeasure.BYTES) as policy:
            with turns.asked_for(caller_id="carol") as other_turn, turns.working(turn=other_turn):
                waiting = [asyncio.create_task(self._print(mocker=mocker, title=title, image_url=PHOTO_URL)) for title in ("First", "Second")]
                await _wait_until(lambda: held_by("alice") == 2 * len(photo))
                with pytest.raises(WorkRefusedError):
                    await self._print(mocker=mocker, title="Third", image_url=PHOTO_URL)
                assert held_by("alice") == 2 * len(photo)
                waiting.append(asyncio.create_task(self._print(mocker=mocker, title="Of another caller", user_id="bob", image_url=PHOTO_URL)))
                await _wait_until(lambda: held_by("bob") == len(photo))
            await asyncio.wait_for(asyncio.gather(*waiting), timeout=WAIT_SECONDS)
            await self._print(mocker=mocker, title="Fourth", image_url=PHOTO_URL)
            await _wait_until(lambda: (held_by("alice"), held_by("bob")) == (0, 0))

        assert max(policy.amounts_at(place=WorkPlace.DOCUMENT_PRINTS, measure=WorkMeasure.BYTES)) == 3 * len(photo)
        assert sorted(engine.ended) == ["First", "Fourth", "Of another caller", "Second"]

    @pytest.mark.parametrize(
        "template",
        [
            pytest.param(TemplateFileForPrint(html=None, template=b"PK letter"), id="office"),
            pytest.param(TemplateFileForPrint(html="<p>été", template=None), id="html"),
        ],
    )
    async def test_the_template_of_a_print_that_waits_counts_among_the_files_its_caller_holds(
        self, mocker: MockerFixture, engine: _ReadingEngine, template: TemplateFileForPrint
    ) -> None:
        turns = PrintTurns(max_working=1)
        mocker.patch.object(doc_gen_generate, "_PRINT_TURNS", turns)
        mocker.patch.object(doc_gen_generate, "read_template_file", mocker.AsyncMock(return_value=template))
        # The engine of these tests prints a layout, whose job carries no template.
        mocker.patch.object(doc_gen_generate, "_render_job_of", _render_job_without_template)

        with recording_work_policy(limits={WorkPlace.DOCUMENT_PRINTS: 10}, limited_measure=WorkMeasure.BYTES) as policy:
            with turns.asked_for(caller_id="bob") as other_turn, turns.working(turn=other_turn):
                waiting = asyncio.create_task(self._print(mocker=mocker, title="First"))
                await _wait_until(lambda: turns.nb_waiting == 1)
                with pytest.raises(WorkRefusedError):
                    await self._print(mocker=mocker, title="Second")
            await asyncio.wait_for(waiting, timeout=WAIT_SECONDS)

        size = 9 if template.template is not None else 8
        assert policy.amounts_at(place=WorkPlace.DOCUMENT_PRINTS, measure=WorkMeasure.BYTES) == [0, size, size, 2 * size]
        assert engine.ended == ["First"]

    async def test_the_prints_of_one_caller_leave_threads_to_another_while_they_wait_for_files(
        self, mocker: MockerFixture, engine: _ReadingEngine
    ) -> None:
        may_answer = asyncio.Event()
        nb_reads = 0

        async def slow_answer(uri: str, *, storage_provider: StorageProviderAbstract, max_bytes: int | None) -> UriBytes:  # ruff: ignore[unused-function-argument]
            nonlocal nb_reads
            nb_reads += 1
            await may_answer.wait()
            return UriBytes(data=b"\x89PNG photo")

        mocker.patch.object(doc_gen_generate, "load_bytes_and_mime_type_from_any_uri", slow_answer)
        max_caller_prints = doc_gen_generate._MAX_CALLER_STARTED_PRINTS  # ruff: ignore[private-member-access] # pyright: ignore[reportPrivateUsage]
        max_prints = doc_gen_generate._MAX_STARTED_PRINTS  # ruff: ignore[private-member-access] # pyright: ignore[reportPrivateUsage]
        slow_prints = [asyncio.create_task(self._print(mocker=mocker, title=PHOTO_URL)) for _ in range(max_prints)]
        await _wait_until(lambda: nb_reads == max_caller_prints)

        await asyncio.wait_for(self._print(mocker=mocker, title="Quick", user_id="bob"), timeout=WAIT_SECONDS)
        assert nb_reads == max_caller_prints
        may_answer.set()
        await asyncio.wait_for(asyncio.gather(*slow_prints), timeout=WAIT_SECONDS)

        assert engine.ended == ["Quick", *[PHOTO_URL] * max_prints]

    @pytest.mark.parametrize("image_url", [pytest.param(None, id="read by the engine"), pytest.param(PHOTO_URL, id="read before the print")])
    async def test_a_print_starts_between_the_quick_reads_of_another_callers_prints(
        self, mocker: MockerFixture, engine: _ReadingEngine, image_url: str | None
    ) -> None:
        turns = PrintTurns(max_working=4)
        mocker.patch.object(doc_gen_generate, "_PRINT_TURNS", turns)
        mocker.patch.object(doc_gen_generate, "_QUICK_READ_SECONDS", WAIT_SECONDS)
        mocker.patch.object(doc_gen_generate, "load_bytes_and_mime_type_from_any_uri", mocker.AsyncMock(return_value=UriBytes(data=b"\x89PNG photo")))
        are_at_work, may_read, other_is_printed = threading.Event(), threading.Event(), threading.Event()
        all_at_work = threading.Barrier(4, action=are_at_work.set)

        def render(*, job: RenderJob, resources: RenderResources) -> RenderedDocument:
            assert job.layout is not None
            if job.layout.title == "Of another caller":
                engine.ended.append(job.layout.title)
                other_is_printed.set()
            else:
                all_at_work.wait(WAIT_SECONDS)
                assert may_read.wait(WAIT_SECONDS)
                for number in range(200):
                    resources.load(uri=PHOTO_URL, position=f"image {number} of the document")
                    if other_is_printed.wait(0.005):
                        break
                engine.ended.append(job.layout.title)
            return RenderedDocument(data=b"done")

        mocker.patch.object(engine, "render", side_effect=render)
        reading = [asyncio.create_task(self._print(mocker=mocker, title="With images", image_url=image_url)) for _ in range(4)]
        await _wait_until(are_at_work.is_set)
        other = asyncio.create_task(self._print(mocker=mocker, title="Of another caller", user_id="bob"))
        await _wait_until(lambda: turns.nb_waiting == 1)
        may_read.set()
        await asyncio.wait_for(asyncio.gather(other, *reading), timeout=WAIT_SECONDS)

        assert engine.ended == ["Of another caller", *["With images"] * 4]

    async def test_the_wait_to_start_is_no_part_of_the_time_the_reads_may_take(self, mocker: MockerFixture, engine: _ReadingEngine) -> None:
        turns = PrintTurns(max_working=1)
        mocker.patch.object(doc_gen_generate, "_PRINT_TURNS", turns)
        limits = doc_gen_generate.doc_gen_limits().model_copy(update={"print_reads_timeout_seconds": 0.5})
        mocker.patch.object(doc_gen_generate, "doc_gen_limits", return_value=limits)
        mocker.patch.object(doc_gen_generate, "load_bytes_and_mime_type_from_any_uri", mocker.AsyncMock(return_value=UriBytes(data=b"\x89PNG photo")))

        with turns.asked_for(caller_id="bob") as other_turn, turns.working(turn=other_turn):
            waiting = asyncio.create_task(self._print(mocker=mocker, title=PHOTO_URL))
            await _wait_until(lambda: turns.nb_waiting == 1)
            await asyncio.sleep(0.6)
        await asyncio.wait_for(waiting, timeout=WAIT_SECONDS)

        assert engine.ended == [PHOTO_URL]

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

    async def test_a_cancelled_print_ends_with_its_engine_and_one_that_has_not_started_at_once(
        self, mocker: MockerFixture, engine: _ReadingEngine
    ) -> None:
        """An engine at work cannot be stopped, so its print ends, and stops counting among its caller's, only once it has ended."""
        is_rendering, may_end = threading.Event(), threading.Event()

        def render(**_kwargs: object) -> RenderedDocument:
            is_rendering.set()
            assert may_end.wait(WAIT_SECONDS)
            return RenderedDocument(data=b"done")

        render_spy = mocker.patch.object(engine, "render", side_effect=render)
        # One thread for the caller, so the second print waits for it.
        threads = PrintThreads(executor=doc_gen_generate._PRINT_EXECUTOR, max_caller_threads=1)  # ruff: ignore[private-member-access] # pyright: ignore[reportPrivateUsage]
        mocker.patch.object(doc_gen_generate, "_PRINT_THREADS", threads)
        submit = mocker.spy(threads, "submit")
        with recording_work_policy() as policy:
            at_work = asyncio.create_task(self._print(mocker=mocker, title="At work"))
            await _wait_until(is_rendering.is_set)
            not_started = asyncio.create_task(self._print(mocker=mocker, title="Not started"))
            await _wait_until(lambda: submit.call_count == 2)
            for print_task in (at_work, not_started):
                print_task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(not_started, timeout=WAIT_SECONDS)
            assert not at_work.done()
            at_work.cancel()
            following = asyncio.create_task(self._print(mocker=mocker, title="Following"))
            await _wait_until(lambda: submit.call_count == 3)
            assert not at_work.done()
            may_end.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(at_work, timeout=WAIT_SECONDS)
            await asyncio.wait_for(following, timeout=WAIT_SECONDS)

        assert policy.amounts_at(place=WorkPlace.DOCUMENT_PRINTS, measure=WorkMeasure.ITEMS) == [1, 2, 2]
        assert render_spy.call_count == 2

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

        with ThreadPoolExecutor(max_workers=3) as executor:
            reading = executor.submit(print_reading)
            assert reads_begun.wait(WAIT_SECONDS)
            holding = executor.submit(print_holding)
            assert holder_works.wait(WAIT_SECONDS)
            starting = executor.submit(print_starting)
            _wait_for_line(turns=turns, length=1)
            file_came.set()
            _wait_for_line(turns=turns, length=2)
            holder_may_end.set()
            for future in (reading, holding, starting):
                future.result(timeout=WAIT_SECONDS)

        assert order == ["resumed", "started"]

    @pytest.mark.parametrize(
        ("caller_id", "expected_order"),
        [
            pytest.param("alice", ["of another caller", "fifth"], id="known caller"),
            pytest.param(None, ["fifth", "of another caller"], id="unknown caller"),
        ],
    )
    def test_a_caller_has_every_turn_until_the_print_of_another_waits(self, caller_id: str | None, expected_order: list[str]) -> None:
        turns = PrintTurns(max_working=4)
        order: list[str] = []
        all_at_work = threading.Barrier(5)
        may_end = [threading.Event() for _ in range(4)]
        owed: list[bool] = []

        def print_holding(number: int) -> None:
            with turns.asked_for(caller_id=caller_id) as turn, turns.working(turn=turn):
                owed.append(turns.is_owed_to_another(turn=turn))
                all_at_work.wait(WAIT_SECONDS)
                assert may_end[number].wait(WAIT_SECONDS)
                owed.append(turns.is_owed_to_another(turn=turn))

        def print_starting(name: str, *, starting_caller_id: str | None) -> None:
            with turns.asked_for(caller_id=starting_caller_id) as turn, turns.working(turn=turn):
                order.append(name)

        with ThreadPoolExecutor(max_workers=6) as executor:
            holding = [executor.submit(print_holding, number) for number in range(4)]
            all_at_work.wait(WAIT_SECONDS)
            starting = [executor.submit(print_starting, "fifth", starting_caller_id=caller_id)]
            _wait_for_line(turns=turns, length=1)
            starting.append(executor.submit(print_starting, "of another caller", starting_caller_id="bob"))
            _wait_for_line(turns=turns, length=2)
            may_end[0].set()
            for future in (holding[0], *starting):
                future.result(timeout=WAIT_SECONDS)
            for event in may_end[1:]:
                event.set()
            for future in holding:
                future.result(timeout=WAIT_SECONDS)

        assert order == expected_order
        assert owed == [False] * 4 + [caller_id is not None] + [False] * 3

    def test_a_caller_leaves_one_turn_to_another_and_no_more(self) -> None:
        turns = PrintTurns(max_working=4)
        all_at_work = threading.Barrier(5)
        all_asked = threading.Barrier(4)
        may_end = threading.Event()

        def print_holding(caller_id: str) -> bool:
            with turns.asked_for(caller_id=caller_id) as turn, turns.working(turn=turn):
                all_at_work.wait(WAIT_SECONDS)
                assert may_end.wait(WAIT_SECONDS)
                is_owed = turns.is_owed_to_another(turn=turn)
                # A turn given up before the others have asked would let bob's print start, and nothing would wait any more.
                all_asked.wait(WAIT_SECONDS)
                return is_owed

        def print_starting() -> None:
            with turns.asked_for(caller_id="bob") as turn, turns.working(turn=turn):
                pass

        with ThreadPoolExecutor(max_workers=5) as executor:
            holding = [executor.submit(print_holding, caller_id) for caller_id in ("alice", "alice", "alice", "bob")]
            all_at_work.wait(WAIT_SECONDS)
            starting = executor.submit(print_starting)
            _wait_for_line(turns=turns, length=1)
            may_end.set()
            owed = [future.result(timeout=WAIT_SECONDS) for future in holding]
            starting.result(timeout=WAIT_SECONDS)

        assert owed == [False] * 4


class TestPrintThreads:
    def test_the_works_of_one_caller_take_their_threads_in_order_and_one_given_up_takes_none(self) -> None:
        begun: list[str] = []
        may_end = threading.Event()

        def work_of(name: str) -> Callable[[], str]:
            def work() -> str:
                begun.append(name)
                assert may_end.wait(WAIT_SECONDS)
                return name

            return work

        with ThreadPoolExecutor(max_workers=2) as executor:
            threads = PrintThreads(executor=executor, max_caller_threads=1)
            first = threads.submit(caller_id="alice", work=work_of("first"))
            given_up = threads.submit(caller_id="alice", work=work_of("given up"))
            second = threads.submit(caller_id="alice", work=work_of("second"))
            third = threads.submit(caller_id="alice", work=work_of("third"))
            other = threads.submit(caller_id="bob", work=work_of("other"))
            for _poll in range(WAIT_SECONDS * 100):
                if len(begun) == 2:
                    break
                threading.Event().wait(0.01)
            assert sorted(begun) == ["first", "other"]
            assert given_up.cancel()
            may_end.set()

            assert [future.result(timeout=WAIT_SECONDS) for future in (first, other, second, third)] == ["first", "other", "second", "third"]

        assert begun[2:] == ["second", "third"]

    def test_a_work_that_waited_is_let_go_once_given_up_or_done(self) -> None:
        class Work:
            def __call__(self) -> str:
                return "printed"

        may_end = threading.Event()
        given_up_work, following_work = Work(), Work()
        held_works = [weakref.ref(given_up_work), weakref.ref(following_work)]
        gc.disable()
        try:
            with ThreadPoolExecutor(max_workers=1) as executor:
                threads = PrintThreads(executor=executor, max_caller_threads=1)
                threads.submit(caller_id="alice", work=lambda: may_end.wait(WAIT_SECONDS))
                given_up = threads.submit(caller_id="alice", work=given_up_work)
                following = threads.submit(caller_id="alice", work=following_work)
                del given_up_work, following_work
                assert given_up.cancel()
                assert held_works[0]() is None
                may_end.set()
                assert following.result(timeout=WAIT_SECONDS) == "printed"
            assert [work() for work in held_works] == [None, None]
        finally:
            gc.enable()

    def test_the_failure_of_a_work_reaches_who_waits_for_it_and_frees_its_thread(self) -> None:
        def fail() -> None:
            msg = "no such font"
            raise ValueError(msg)

        with ThreadPoolExecutor(max_workers=1) as executor:
            threads = PrintThreads(executor=executor, max_caller_threads=1)
            failed = threads.submit(caller_id=None, work=fail)
            following = threads.submit(caller_id=None, work=lambda: "printed")

            with pytest.raises(ValueError, match="no such font"):
                failed.result(timeout=WAIT_SECONDS)
            assert following.result(timeout=WAIT_SECONDS) == "printed"
