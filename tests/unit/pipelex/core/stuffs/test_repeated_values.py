"""What writing a run's values out repeats of the parts they share, and the limits that bound it."""

from typing import Callable

import pytest
from pytest_mock import MockerFixture

from pipelex.config import get_config, repeated_values_limits_from_config
from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.pipes.pipe_output import PipeOutput
from pipelex.core.stuffs.exceptions import RepeatedValuesOverLimitError
from pipelex.core.stuffs.list_content import ListContent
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
from pipelex.system.job_metadata import JobMetadata, RunMetadata
from pipelex.tools.misc.toml_utils import load_toml_from_path

SMALL_LIMITS = RepeatedValuesLimits(max_values=50, max_characters=500)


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


class TestRepeatedValues:
    def test_a_value_sharing_nothing_repeats_nothing_however_large(self) -> None:
        texts = ListContent[TextContent](items=[TextContent(text=f"paragraph {index}") for index in range(2000)])

        assert measure_repeats(value=texts) == Repeats(values=0, characters=0)

    def test_a_part_held_twice_is_written_once_more(self) -> None:
        shared = TextContent(text="hello")
        alone = measure_repeats(value=ListContent[StuffContent](items=[shared, TextContent(text="world")]))

        twice = measure_repeats(value=ListContent[StuffContent](items=[shared, shared]))

        assert alone == Repeats(values=0, characters=0)
        assert twice.characters == len("hello")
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
        assert repeats.characters == 3 * (2**200 - 1)

    def test_values_added_one_by_one_repeat_what_they_repeat_measured_together(self) -> None:
        shared = _pairs_chain(depth=4, text="abc")
        values: list[object] = [ListContent[StuffContent](items=[shared, TextContent(text=f"own {index}")]) for index in range(6)]
        meter = RepeatsMeter()

        for value in values:
            meter.add(value=value)

        assert meter.repeats == measure_repeats(value=values)
        assert meter.repeats.characters == 5 * 3 * 2**4 + 3 * (2**4 - 1)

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

    def test_a_part_added_after_the_value_holding_it_repeats_whole(self) -> None:
        part = ListContent[StuffContent](items=[TextContent(text="hello"), TextContent(text="world")])
        whole = ListContent[StuffContent](items=[part, TextContent(text="alone")])
        meter = RepeatsMeter()

        assert meter.add(value=whole) == Repeats(values=0, characters=0)
        repeats = meter.add(value=part)

        assert repeats == measure_repeats(value=[whole, part])
        assert repeats.characters == len("hello") + len("world")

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

    @pytest.mark.asyncio(loop_scope="class")
    async def test_a_pipe_whose_output_repeats_past_the_limits_fails_its_run(
        self,
        mocker: MockerFixture,
        load_empty_library: Callable[[], str],
    ) -> None:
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
        mocker.patch.object(PipeLLM, "live_run_pipe", mocker.AsyncMock(return_value=_memory_of(contents=[_pairs_chain(depth=10, text="abc")])))
        job_metadata = JobMetadata(
            run_metadata=RunMetadata(storage_scope="test/scope", read_scope=None, user_id="pytest", pipeline_run_id="test-run")
        )

        with pytest.raises(RepeatedValuesOverLimitError) as exc_info:
            await pipe.run_pipe(
                job_metadata=job_metadata,
                working_memory=WorkingMemoryFactory.make_empty(),
                pipe_run_params=PipeRunParamsFactory.make_run_params(),
            )

        assert exc_info.value.slot == "the output of the pipe 'combine'"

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
