"""What writing a run's values out repeats of the parts they share, and the limits that bound it."""

import contextlib
import gc
import weakref
from typing import Callable

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pytest_mock import MockerFixture

from pipelex.config import get_config, repeated_values_limits_from_config
from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.pipes.pipe_output import PipeOutput
from pipelex.core.stuffs.composite_content import CompositeContent
from pipelex.core.stuffs.exceptions import RepeatedValuesOverLimitError
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.number_content import NumberContent
from pipelex.core.stuffs.repeated_values import (
    REPEATED_VALUES_FALLBACK,
    RepeatedValuesLimits,
    Repeats,
    RepeatsMeter,
    ensure_repeats_within_limits,
    measure_repeats,
    repeated_values_limits,
    repeated_values_limits_slot,
)
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.core.stuffs.text_content import TextContent
from pipelex.pipe_machinery.pipe_abstract import InputPresenceScan
from pipelex.pipe_machinery.pipe_factory import PipeFactory
from pipelex.pipe_operators.llm.pipe_llm import PipeLLM
from pipelex.pipe_operators.llm.pipe_llm_blueprint import PipeLLMBlueprint
from pipelex.pipe_run.pipe_run_params_factory import PipeRunParamsFactory
from pipelex.runtime_hub import RuntimeHub
from pipelex.system.configuration.config_loader import ConfigLoader
from pipelex.system.job_metadata import JobMetadata, OtelContext, RunMetadata
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.telemetry.otel_constants import OTelConstants, PipelexSpanAttr, SpanOutcome
from pipelex.system.telemetry.otel_factory import OtelFactory
from pipelex.system.telemetry.telemetry_manager_abstract import TelemetryManagerAbstract
from pipelex.tools.misc.toml_utils import load_toml_from_path

SMALL_LIMITS = RepeatedValuesLimits(max_values=50, max_characters=500)


class _Measures(StructuredContent):
    numbers: list[int]
    label: str


class _Readings(StructuredContent):
    numbers: list[float]
    label: str


class _Annotated(StructuredContent):
    numbers: list[int]
    label: str
    notes: list[str]


def _pairs_chain(*, depth: int, text: str) -> StuffContent:
    """A value whose every level holds the level below twice: a few objects held, two to the depth written out."""
    level: StuffContent = TextContent(text=text)
    for _ in range(depth):
        level = ListContent[StuffContent](items=[level, level])
    return level


def _memory_of(*, contents: list[StuffContent]) -> PipeOutput:
    concept = ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.TEXT)
    stuffs = [StuffFactory.make_stuff(concept=concept, content=content, name=f"value_{index}") for index, content in enumerate(contents)]
    return PipeOutput(working_memory=WorkingMemoryFactory.make_from_multiple_stuffs(stuffs, main_name="value_0"))


def _names_of(content: StuffContent) -> int:
    """The characters of the names of a content's own fields."""
    return sum(len(name) for name in type(content).model_fields)


_TEXT_NAMES = _names_of(TextContent(text=""))
_LIST_NAMES = len("items")


class TestRepeatedValues:
    def test_a_value_sharing_nothing_repeats_nothing_however_large(self) -> None:
        texts = ListContent[TextContent](items=[TextContent(text=f"paragraph {index}") for index in range(2000)])

        assert measure_repeats(value=texts) == Repeats(values=0, characters=0)

    def test_a_shared_object_repeats_the_names_of_its_fields(self) -> None:
        """A dump writes an object's field names again at each place holding it, an extra field's included."""
        composite = CompositeContent.model_validate({"a_component_with_a_long_name": TextContent(text="x")})

        twice = measure_repeats(value=ListContent[StuffContent](items=[composite, composite]))

        assert twice.characters == len("a_component_with_a_long_name") + _TEXT_NAMES + len("x")

    @pytest.mark.parametrize(
        ("number", "digits"),
        [
            pytest.param(0, 1, id="zero"),
            pytest.param(7, 1, id="one-digit"),
            pytest.param(-12, 2, id="negative"),
            pytest.param(10**100, 101, id="long"),
            pytest.param(10**5000 - 1, 5000, id="longer-than-python-writes"),
        ],
    )
    def test_an_integer_held_many_times_repeats_its_digits(self, number: int, digits: int) -> None:
        shared = [number]
        repeats = measure_repeats(value=[shared] * 3)

        assert 2 * digits <= repeats.characters <= 2 * (digits + 1)

    def test_a_part_held_twice_is_written_once_more(self) -> None:
        shared = TextContent(text="hello")
        alone = measure_repeats(value=ListContent[StuffContent](items=[shared, TextContent(text="world")]))

        twice = measure_repeats(value=ListContent[StuffContent](items=[shared, shared]))

        assert alone == Repeats(values=0, characters=0)
        assert twice.characters == _TEXT_NAMES + len("hello")
        assert twice.values > 0

    def test_a_text_held_in_several_fields_repeats_its_characters(self) -> None:
        """One input copied with `from` into several text fields is one string held in each: written once per field."""
        shared_text = "x" * 1000
        fields = ListContent[StuffContent](items=[TextContent(text=shared_text) for _ in range(5)])

        assert measure_repeats(value=fields).characters == 4 * len(shared_text)

    def test_empty_containers_the_interpreter_shares_repeat_nothing(self) -> None:
        """Every empty tuple is one object: a value whose items each hold one shares nothing meaningful."""
        items = ListContent[StuffContent](items=[ListContent[StuffContent](items=[]) for _ in range(50)])
        empty_tuples: list[object] = [() for _ in range(50)]

        assert measure_repeats(value=items) == Repeats(values=0, characters=0)
        assert measure_repeats(value=empty_tuples) == Repeats(values=0, characters=0)

    def test_a_long_chain_of_doubled_parts_is_measured_without_writing_it(self) -> None:
        """Each level written out doubles the last: the measure counts two to the depth while visiting each part once."""
        repeats = measure_repeats(value=_pairs_chain(depth=200, text="abc"))

        assert repeats.values > 2**200
        nb_texts = 2**200
        # Each level holds two lists of the level below, and only one of each level is distinct.
        assert repeats.characters == (3 + _TEXT_NAMES) * nb_texts - 3 - _TEXT_NAMES + _LIST_NAMES * (nb_texts - 1 - 200)

    def test_values_added_one_by_one_repeat_what_they_repeat_measured_together(self) -> None:
        shared = _pairs_chain(depth=4, text="abc")
        values: list[object] = [ListContent[StuffContent](items=[shared, TextContent(text=f"own {index}")]) for index in range(6)]
        meter = RepeatsMeter()

        for value in values:
            meter.add(value=value)

        assert meter.repeats == measure_repeats(value=values)
        written_once = (3 + _TEXT_NAMES) * 2**4 + _LIST_NAMES * (2**4 - 1)
        distinct = 3 + _TEXT_NAMES + _LIST_NAMES * 4
        assert meter.repeats.characters == 6 * written_once - distinct

    def test_a_part_an_earlier_value_held_repeats_in_every_later_one(self) -> None:
        """Distinct values each holding one text, such as composed outputs copying one input, repeat it but once."""
        shared_text = "x" * 1000
        meter = RepeatsMeter()

        meter.add(value=TextContent(text=shared_text))
        for _ in range(4):
            meter.add(value=ListContent[StuffContent](items=[TextContent(text=shared_text)]))

        assert meter.repeats.characters == 4 * len(shared_text)

    def test_values_sharing_nothing_repeat_nothing_together(self) -> None:
        meter = RepeatsMeter()

        for index in range(50):
            meter.add(value=ListContent[TextContent](items=[TextContent(text=f"paragraph {index}")]))
        meter.add(value="a scalar")

        assert meter.repeats == Repeats(values=0, characters=0)

    @pytest.mark.parametrize("is_copy_first", [False, True])
    def test_a_noted_copy_repeats_the_value_it_was_copied_from(self, is_copy_first: bool) -> None:
        """Whichever is written first, the two are written as one value held in two places would be."""
        origin = ListContent[NumberContent](items=[NumberContent(number=index) for index in range(20)])
        copied = origin.model_copy(deep=True)
        meter = RepeatsMeter()
        owner = TextContent(text="owner")
        meter.note_copy(origin=origin, copied=copied, owner=owner)

        first, second = (copied, origin) if is_copy_first else (origin, copied)
        meter.add(value=first)
        repeats = meter.add(value=second)

        together = RepeatsMeter()
        together.add(value=origin)
        assert repeats == together.add(value=origin)

    def test_a_copy_of_a_noted_copy_repeats_the_first_value(self) -> None:
        origin = ListContent[NumberContent](items=[NumberContent(number=index) for index in range(20)])
        owner = TextContent(text="owner")
        meter = RepeatsMeter()
        meter.add(value=origin)
        copied = origin
        for _ in range(3):
            next_copy = copied.model_copy(deep=True)
            meter.note_copy(origin=copied, copied=next_copy, owner=owner)
            copied = next_copy

        together = RepeatsMeter()
        together.add(value=origin)
        assert meter.add(value=copied) == together.add(value=origin)

    def test_what_is_added_to_a_copy_is_distinct(self) -> None:
        origin = ListContent[NumberContent](items=[NumberContent(number=1)])
        copied = origin.model_copy(deep=True)
        owner = TextContent(text="owner")
        meter = RepeatsMeter()
        meter.add(value=origin)
        meter.note_copy(origin=origin, copied=copied, owner=owner)
        copied.items.extend(NumberContent(number=index) for index in range(2, 50))

        together = RepeatsMeter()
        together.add(value=origin)
        assert meter.add(value=copied) == together.add(value=origin)

    @pytest.mark.parametrize(
        ("changed", "repeated_values", "repeated_digits"),
        [
            pytest.param([1, 2, 3, 40, 50], 4, 3, id="added"),
            pytest.param([10, 20, 30], 1, 0, id="replaced"),
            pytest.param([10, 2, 3], 3, 2, id="one-replaced"),
            pytest.param([1], 2, 1, id="removed"),
        ],
    )
    def test_only_the_scalars_a_changed_copy_still_shares_repeat(self, changed: list[int], repeated_values: int, repeated_digits: int) -> None:
        origin = [1, 2, 3]
        copied = list(origin)
        owner = TextContent(text="owner")
        meter = RepeatsMeter()
        meter.add(value=origin)
        meter.note_copy(origin=origin, copied=copied, owner=owner)
        copied[:] = changed

        assert meter.add(value=copied) == Repeats(values=repeated_values, characters=repeated_digits)

    @pytest.mark.parametrize(
        ("origin", "rebuilt", "repeated_values"),
        [
            pytest.param(_Measures(numbers=[1, 2, 3], label="a"), _Readings(numbers=[1.0, 2.0, 3.0], label="a"), 6, id="numbers-of-another-type"),
            pytest.param([NumberContent(number=1), NumberContent(number=2)], [1, 2], 3, id="wrapped-numbers-as-bare-ones"),
            pytest.param(
                _Measures(numbers=[1, 2, 3], label="a"), _Annotated(numbers=[1, 2, 3], label="a", notes=["new", "notes"]), 6, id="parts-added"
            ),
        ],
    )
    def test_a_value_built_as_another_type_repeats_what_it_holds_of_its_source(self, origin: object, rebuilt: object, repeated_values: int) -> None:
        """A value, each part it has in common with its source and each scalar count once more, whatever type each took."""
        owner = TextContent(text="owner")
        meter = RepeatsMeter()
        meter.add(value=origin)
        meter.note_copy(origin=origin, copied=rebuilt, owner=owner, is_rebuilt=True)

        assert meter.add(value=rebuilt).values == repeated_values

    def test_the_digits_of_a_number_taken_out_of_its_content_repeat(self) -> None:
        digits = 30
        numbers = [10 ** (digits - 1) + index for index in range(4)]
        origin = [NumberContent(number=number) for number in numbers]
        rebuilt = list(numbers)
        owner = TextContent(text="owner")
        meter = RepeatsMeter()
        meter.add(value=origin)
        meter.note_copy(origin=origin, copied=rebuilt, owner=owner, is_rebuilt=True)

        assert meter.add(value=rebuilt).characters >= len(numbers) * digits

    def test_a_copy_of_a_value_built_as_another_type_repeats_its_source(self) -> None:
        origin = _Measures(numbers=[1, 2, 3], label="a")
        rebuilt = _Readings(numbers=[1.0, 2.0, 3.0], label="a")
        copied = rebuilt.model_copy(deep=True)
        owner = TextContent(text="owner")
        meter = RepeatsMeter()
        meter.add(value=origin)
        meter.note_copy(origin=origin, copied=rebuilt, owner=owner, is_rebuilt=True)
        meter.note_copy(origin=rebuilt, copied=copied, owner=owner)

        assert meter.add(value=copied).values == 6

    @pytest.mark.parametrize("is_rebuilt_added", [True, False])
    def test_what_changed_in_a_copy_of_a_value_built_as_another_type_is_new(self, is_rebuilt_added: bool) -> None:
        origin = list(range(100))
        rebuilt = [float(number) for number in origin]
        copied = list(rebuilt)
        owner = TextContent(text="owner")
        meter = RepeatsMeter()
        meter.add(value=origin)
        meter.note_copy(origin=origin, copied=rebuilt, owner=owner, is_rebuilt=True)
        meter.note_copy(origin=rebuilt, copied=copied, owner=owner)
        if is_rebuilt_added:
            meter.add(value=rebuilt)
        repeated_before = meter.repeats.values
        copied[:] = [number + 0.5 for number in copied]

        assert meter.add(value=copied).values - repeated_before == 1

    def test_a_copy_never_measured_is_dropped_with_its_owner(self) -> None:
        origin = ListContent[NumberContent](items=[NumberContent(number=1)])
        copied = origin.model_copy(deep=True)
        owner = TextContent(text="owner")
        meter = RepeatsMeter()
        meter.note_copy(origin=origin, copied=copied, owner=owner)
        copied_ref = weakref.ref(copied)
        del copied
        gc.collect()
        assert copied_ref() is not None

        del owner
        gc.collect()

        assert copied_ref() is None

    def test_a_part_added_after_the_value_holding_it_repeats_whole(self) -> None:
        part = ListContent[StuffContent](items=[TextContent(text="hello"), TextContent(text="world")])
        whole = ListContent[StuffContent](items=[part, TextContent(text="alone")])
        meter = RepeatsMeter()

        assert meter.add(value=whole) == Repeats(values=0, characters=0)
        repeats = meter.add(value=part)

        assert repeats == measure_repeats(value=[whole, part])
        assert repeats.characters == len("hello") + len("world") + 2 * _TEXT_NAMES + _LIST_NAMES

    @pytest.mark.parametrize("unit", ["values", "characters"])
    def test_a_value_repeating_exactly_what_a_limit_allows_is_kept(self, unit: str) -> None:
        value = _pairs_chain(depth=3, text="abc")
        repeats = measure_repeats(value=value)
        limits = RepeatedValuesLimits(
            max_values=repeats.values if unit == "values" else 10_000,
            max_characters=repeats.characters if unit == "characters" else 10_000,
        )

        ensure_repeats_within_limits(value=value, slot="the output of the pipe 'combine'", limits=limits)

    @pytest.mark.parametrize(
        ("limits", "refused_unit", "refused_limit"),
        [
            (SMALL_LIMITS, "values", SMALL_LIMITS.max_values),
            (RepeatedValuesLimits(max_values=10_000, max_characters=50), "characters", 50),
        ],
    )
    def test_a_value_past_a_limit_is_refused_naming_it(self, limits: RepeatedValuesLimits, refused_unit: str, refused_limit: int) -> None:
        with pytest.raises(RepeatedValuesOverLimitError) as exc_info:
            ensure_repeats_within_limits(value=_pairs_chain(depth=6, text="abc"), slot="the output of the pipe 'combine'", limits=limits)

        assert exc_info.value.problem_params() == {"slot": "the output of the pipe 'combine'", "unit": refused_unit, "limit": refused_limit}

    def test_dumping_values_that_share_one_part_is_refused_past_the_limits(self, mocker: MockerFixture) -> None:
        """Each value repeats little alone; written out together they repeat their shared part once for each."""
        mocker.patch.object(repeated_values_limits_slot, "resolve", return_value=SMALL_LIMITS)
        shared = _pairs_chain(depth=3, text="abc")
        pipe_output = _memory_of(contents=[ListContent[StuffContent](items=[shared]) for _ in range(20)])

        with pytest.raises(RepeatedValuesOverLimitError) as exc_info:
            pipe_output.working_memory.dump_for_transport()
        with pytest.raises(RepeatedValuesOverLimitError):
            pipe_output.working_memory.smart_dump()

        assert exc_info.value.slot == "the run's values"

    @pytest.mark.parametrize(("run_mode", "run_method"), [(PipeRunMode.LIVE, "_live_run_pipe"), (PipeRunMode.DRY, "_dry_run_pipe")])
    @pytest.mark.asyncio(loop_scope="class")
    async def test_a_pipe_whose_output_repeats_past_the_limits_fails_its_run(
        self,
        mocker: MockerFixture,
        load_empty_library: Callable[[], str],
        run_mode: PipeRunMode,
        run_method: str,
    ) -> None:
        """A live run and a dry one each hold the output to the limits at a place of their own."""
        load_empty_library()
        mocker.patch.object(repeated_values_limits_slot, "resolve", return_value=SMALL_LIMITS)
        pipe = PipeFactory[PipeLLM].make_from_blueprint(
            domain_code="combining",
            pipe_code="combine",
            blueprint=PipeLLMBlueprint(description="Combine the parts.", output="native.Text", prompt="Combine."),
        )
        empty_presence_scan = InputPresenceScan(missing_names=[], forced_absent=[], liftable=[])
        mocker.patch.object(PipeLLM, "validate_before_run", mocker.AsyncMock(return_value=empty_presence_scan))
        mocker.patch.object(PipeLLM, "validate_after_run", mocker.AsyncMock(return_value=None))
        mocker.patch.object(PipeLLM, run_method, mocker.AsyncMock(return_value=_memory_of(contents=[_pairs_chain(depth=10, text="abc")])))
        job_metadata = JobMetadata(
            run_metadata=RunMetadata(storage_scope="test/scope", read_scope=None, user_id="pytest", pipeline_run_id="test-run")
        )

        with pytest.raises(RepeatedValuesOverLimitError) as exc_info:
            await pipe.run_pipe(
                job_metadata=job_metadata,
                working_memory=WorkingMemoryFactory.make_empty(),
                pipe_run_params=PipeRunParamsFactory.make_run_params(pipe_run_mode=run_mode),
            )

        assert exc_info.value.slot == "the output of the pipe 'combine'"

    @pytest.mark.parametrize(("depth", "is_refused"), [(2, False), (10, True)], ids=["within the limits", "past the limits"])
    @pytest.mark.asyncio(loop_scope="class")
    async def test_a_live_pipe_s_output_is_held_to_the_limits_before_its_span_writes_it_out(
        self,
        mocker: MockerFixture,
        load_empty_library: Callable[[], str],
        span_exporter: InMemorySpanExporter,
        depth: int,
        is_refused: bool,
    ) -> None:
        """A span that records the output writes one within the limits, and ends as a failure on one past them."""
        load_empty_library()
        mocker.patch.object(repeated_values_limits_slot, "resolve", return_value=SMALL_LIMITS)
        mocker.patch.object(TelemetryManagerAbstract, "get_langfuse_enabled", return_value=True)
        make_output_json = mocker.spy(OtelFactory, "make_output_json")
        pipe = PipeFactory[PipeLLM].make_from_blueprint(
            domain_code="combining",
            pipe_code="combine",
            blueprint=PipeLLMBlueprint(description="Combine the parts.", output="native.Text", prompt="Combine."),
        )
        pipe_output = _memory_of(contents=[_pairs_chain(depth=depth, text="abc")])
        mocker.patch.object(PipeLLM, "_live_run_pipe", mocker.AsyncMock(return_value=pipe_output))
        job_metadata = JobMetadata(
            run_metadata=RunMetadata(storage_scope="test/scope", read_scope=None, user_id="pytest", pipeline_run_id="test-run"),
            otel_context=OtelContext(
                trace_id=0x0123456789ABCDEF0123456789ABCDEF,
                trace_name="combine",
                trace_name_redacted="combine",
                span_id=OTelConstants.OTEL_VIRTUAL_ROOT_PARENT_SPAN_ID,
                is_sampled=True,
            ),
        )

        with pytest.raises(RepeatedValuesOverLimitError) if is_refused else contextlib.nullcontext():
            await pipe.live_run_pipe(
                job_metadata=job_metadata,
                working_memory=WorkingMemoryFactory.make_empty(),
                pipe_run_params=PipeRunParamsFactory.make_run_params(),
            )

        assert make_output_json.call_count == (0 if is_refused else 1)
        [span] = span_exporter.get_finished_spans()
        assert span.attributes is not None
        assert span.attributes[PipelexSpanAttr.OUTCOME] == (SpanOutcome.FAILURE if is_refused else SpanOutcome.SUCCESS)

    def test_the_fallback_is_the_value_the_shipped_config_sets(self) -> None:
        """The limits a process without a config is held to are the shipped defaults, so the two cannot drift apart."""
        shipped_method_limits = load_toml_from_path(ConfigLoader().pipelex_root_dir / "pipelex.toml")["interpreter"]["method_limits"]

        assert shipped_method_limits["max_repeated_values"] == REPEATED_VALUES_FALLBACK.max_values
        assert shipped_method_limits["max_repeated_characters"] == REPEATED_VALUES_FALLBACK.max_characters

    def test_without_a_config_the_limits_still_hold(self, mocker: MockerFixture) -> None:
        mocker.patch.object(RuntimeHub, "_instance", None)

        assert repeated_values_limits_from_config() == REPEATED_VALUES_FALLBACK

    def test_a_loaded_config_sets_the_limits(self, mocker: MockerFixture) -> None:
        mocker.patch.object(get_config().interpreter.method_limits, "max_repeated_values", 12)

        assert repeated_values_limits().max_values == 12
