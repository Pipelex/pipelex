import random
from collections.abc import Callable

import pytest
from pytest_mock import MockerFixture

from pipelex.config import get_config
from pipelex.errors.problem import ProblemView
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.interpreter_hub import get_library_manager
from pipelex.libraries.library_crate_factory import LibraryCrateFactory
from pipelex.mthds_parsing.parser import MthdsParser
from pipelex.pipe_controllers.controller_walk_memo import current_library_state, walks_in
from pipelex.pipe_controllers.exceptions import NeededInputsWalkBudgetError
from pipelex.pipe_machinery.pipe_abstract import PipeAbstract
from pipelex.pipeline.controller_taint import collect_controller_taint_analyses
from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.validate_in_process import validate_bundles_in_process
from tests.integration.pipelex.pipes.controller.drawn_methods import draw_method
from tests.integration.pipelex.pipes.controller.outline_methods import (
    HEADER,
    MakeOutline,
    condition_outline,
    conditions_only_outline,
    disagreeing_outline,
    filing_outline,
    one_note_outline,
    one_note_parallel,
    optional_inputs_outline,
    parallel_outline,
    round_table,
    sequence_outline,
    single_sequence_outline,
    wide_outline,
)

_LIMIT_NAME = "max_needed_inputs_walk_steps"
_LOOPING_OUTLINES = [sequence_outline, single_sequence_outline, parallel_outline, condition_outline, conditions_only_outline]

# A draft written, then reviewed: the review may ask for another draft, which reads the notes the first one took.
_REVIEWED_DRAFT = (
    HEADER
    + """
[pipe.write_draft]
type = "PipeSequence"
description = "Writes a draft and has it reviewed"
inputs = { topic = "Text", audience = "Text", notes = "Text?" }
output = "Text"
steps = [
  { pipe = "draft_text", result = "draft" },
  { pipe = "review_draft", result = "reviewed" },
]

[pipe.draft_text]
type = "PipeCompose"
description = "Writes the draft"
inputs = { topic = "Text", notes = "Text?" }
output = "Text"
template = "{{ topic }} {% if notes %}{{ notes }}{% endif %}"

[pipe.review_draft]
type = "PipeCondition"
description = "Publishes the draft or writes another"
inputs = { draft = "Text", topic = "Text", audience = "Text", notes = "Text?" }
output = "Text"
expression = "draft.text"
outcomes = { again = "write_draft", good = "publish" }
default_outcome = "publish"

[pipe.publish]
type = "PipeCompose"
description = "Publishes the draft"
inputs = { draft = "Text", audience = "Text" }
output = "Text"
template = "$draft $audience"
"""
)


def _load(*, library_id: str, mthds_content: str) -> list[PipeAbstract]:
    blueprint = MthdsParser.make_pipelex_bundle_blueprint(mthds_content=mthds_content, mthds_source="outline.mthds")
    return get_library_manager().load_from_blueprints(library_id=library_id, blueprints=[blueprint])


def _load_unvalidated(*, library_id: str, mthds_content: str) -> list[PipeAbstract]:
    """Load a method as a worker does, trusting the validation made when the run was submitted."""
    blueprint = MthdsParser.make_pipelex_bundle_blueprint(mthds_content=mthds_content, mthds_source="outline.mthds")
    crate = LibraryCrateFactory.make_from_blueprints(blueprints=[blueprint])
    return get_library_manager().load_from_crate(library_id=library_id, crate=crate, is_crate_prevalidated=True)


def _step_count() -> int:
    """The steps taken by all the walks made in the current library so far."""
    return walks_in(library_state=current_library_state()).step_count


def _ask_for_all_walks(*, pipes: list[PipeAbstract]) -> None:
    """Ask each pipe for what its walks derive, one pipe after the other."""
    for pipe in pipes:
        pipe.needed_inputs()
        pipe.memory_writes()
        pipe.required_variables()


def _ask_everything(*, pipes: list[PipeAbstract]) -> None:
    """Ask each pipe for all that a run reads by walking the pipes it reaches."""
    _ask_for_all_walks(pipes=pipes)
    collect_controller_taint_analyses(pipes)


class TestNeededInputsWalkBudget:
    @pytest.mark.parametrize(
        "mthds_content",
        [
            pytest.param(condition_outline(depth=14, has_loop=True), id="conditions_starting_over"),
            pytest.param(conditions_only_outline(depth=14, has_loop=True), id="conditions_only"),
            pytest.param(round_table(nb_pipes=14), id="conditions_choosing_each_other"),
        ],
    )
    def test_a_method_past_the_default_budget_is_refused_when_it_loads(self, load_empty_library: Callable[[], str], mthds_content: str) -> None:
        """A loop whose pipes call each other back in many ways is refused after the steps of the budget, naming it."""
        with pytest.raises(NeededInputsWalkBudgetError) as exc_info:
            _load(library_id=load_empty_library(), mthds_content=mthds_content)

        budget = get_config().interpreter.method_limits.max_needed_inputs_walk_steps
        assert exc_info.value.budget == budget
        assert f"{budget:,} steps" in str(exc_info.value)
        problem = exc_info.value.to_problem(view=ProblemView.OPERATOR)
        assert problem.code == PipelexErrorCode.DEPLOYMENT_NEEDED_INPUTS_WALK_BUDGET_EXCEEDED
        assert problem.params is not None
        assert problem.params.model_dump(exclude_none=True) == {"budget": budget}

    @pytest.mark.asyncio(loop_scope="class")
    async def test_a_validation_reports_a_method_past_the_budget(self) -> None:
        with pytest.raises(ValidateBundleError) as exc_info:
            await validate_bundles_in_process(mthds_contents=[round_table(nb_pipes=14)])

        problem = exc_info.value.to_problem(view=ProblemView.OPERATOR)
        assert [item.code for item in problem.errors or []] == [PipelexErrorCode.DEPLOYMENT_NEEDED_INPUTS_WALK_BUDGET_EXCEEDED]

    def test_the_budget_is_exactly_the_most_steps_a_method_may_take(self, load_empty_library: Callable[[], str], mocker: MockerFixture) -> None:
        mthds_content = condition_outline(depth=5, has_loop=True)
        _load(library_id=load_empty_library(), mthds_content=mthds_content)
        nb_steps = _step_count()
        assert nb_steps > 0

        limits = get_config().interpreter.method_limits
        mocker.patch.object(limits, _LIMIT_NAME, nb_steps)
        _load(library_id=load_empty_library(), mthds_content=mthds_content)

        mocker.patch.object(limits, _LIMIT_NAME, nb_steps - 1)
        with pytest.raises(NeededInputsWalkBudgetError):
            _load(library_id=load_empty_library(), mthds_content=mthds_content)

    def test_all_the_pipes_of_a_library_share_one_budget(self, load_empty_library: Callable[[], str], mocker: MockerFixture) -> None:
        """A method whose every pipe is walked within the budget is refused when they pass it together."""
        table = round_table(nb_pipes=5)
        _load(library_id=load_empty_library(), mthds_content=table)
        steps_of_one_table = _step_count()

        other_tables = "".join(table.removeprefix(HEADER).replace("seat_", f"seat_{letter}_").replace("last", f"last_{letter}") for letter in "bcd")
        mocker.patch.object(get_config().interpreter.method_limits, _LIMIT_NAME, 3 * steps_of_one_table)
        with pytest.raises(NeededInputsWalkBudgetError):
            _load(library_id=load_empty_library(), mthds_content=table + other_tables)

    def test_finding_the_needed_inputs_counts_the_names_each_call_stores(self, load_empty_library: Callable[[], str]) -> None:
        """A step whose pipe needs one input and stores many names counts for the names too, which the walk looks up."""
        nb_names = 200
        step_counts: list[int] = []
        for nb_calls in (20, 40):
            pipes = _load_unvalidated(library_id=load_empty_library(), mthds_content=filing_outline(nb_names=nb_names, nb_calls=nb_calls))
            next(pipe for pipe in pipes if pipe.code == "file_all").needed_inputs()
            step_counts.append(_step_count())
        assert step_counts[1] - step_counts[0] >= 20 * nb_names / 10

    # Drawn methods holding loops of sequences, parallels and conditions, in which a controller handing the pipes it calls every
    # pipe its walk is inside of, and not only those the walk stops at, takes a number of steps that depends on the order.
    @pytest.mark.parametrize("seed", [25, 74, 178, 194, 226, 254])
    def test_the_steps_of_a_method_do_not_depend_on_the_order_its_pipes_are_walked_in(self, load_empty_library: Callable[[], str], seed: int) -> None:
        mthds_content = draw_method(rng=random.Random(seed), nb_controllers=5).mthds_content
        step_counts: list[int] = []
        for step in (1, -1):
            _ask_for_all_walks(pipes=_load_unvalidated(library_id=load_empty_library(), mthds_content=mthds_content)[::step])
            step_counts.append(_step_count())
        assert step_counts[0] == step_counts[1] > 0

    def test_naming_the_pipes_of_a_method_otherwise_changes_no_step_count(self, load_empty_library: Callable[[], str]) -> None:
        """The outcomes of each condition here need the note under one spec: where they disagree, the order they are read in may change the count."""
        step_counts: set[int] = set()
        for prefix in ("side", "branch", "way", "road", "door", "path"):
            _load(library_id=load_empty_library(), mthds_content=condition_outline(depth=6, has_loop=True, prefix=prefix))
            step_counts.add(_step_count())
        assert len(step_counts) == 1

    @pytest.mark.parametrize(
        "mthds_content",
        [
            pytest.param(sequence_outline(depth=6, has_loop=True), id="sequences"),
            pytest.param(single_sequence_outline(depth=6, has_loop=True), id="single_sequences"),
            pytest.param(parallel_outline(depth=6, has_loop=True), id="parallels"),
            pytest.param(condition_outline(depth=6, has_loop=True), id="conditions"),
            pytest.param(conditions_only_outline(depth=6, has_loop=True), id="conditions_only"),
            # A run asks such a parallel which of its branches may give nothing, which the load worked out though nothing stores them.
            pytest.param(one_note_parallel(depth=4), id="parallel_keeping_its_results"),
        ],
    )
    def test_a_run_of_a_validated_method_takes_no_step(self, load_empty_library: Callable[[], str], mthds_content: str) -> None:
        """A library kept for many runs reads what its load worked out, so it never comes closer to the budget."""
        pipes = _load(library_id=load_empty_library(), mthds_content=mthds_content)
        nb_steps = _step_count()

        for _ in range(3):
            _ask_everything(pipes=pipes)

        assert _step_count() == nb_steps

    @pytest.mark.parametrize("make_outline", _LOOPING_OUTLINES)
    def test_a_method_loaded_without_its_validation_holds_the_same_budget(
        self, load_empty_library: Callable[[], str], mocker: MockerFixture, make_outline: MakeOutline
    ) -> None:
        """A worker walks for itself, taking no more steps than the validation did, and is refused past the budget all the same."""
        mthds_content = make_outline(depth=6, has_loop=True)
        _load(library_id=load_empty_library(), mthds_content=mthds_content)
        steps_of_the_validation = _step_count()

        limits = get_config().interpreter.method_limits
        mocker.patch.object(limits, _LIMIT_NAME, steps_of_the_validation)
        _ask_everything(pipes=_load_unvalidated(library_id=load_empty_library(), mthds_content=mthds_content))
        assert 0 < _step_count() <= steps_of_the_validation

        mocker.patch.object(limits, _LIMIT_NAME, 10)
        with pytest.raises(NeededInputsWalkBudgetError):
            _ask_everything(pipes=_load_unvalidated(library_id=load_empty_library(), mthds_content=mthds_content))

    def test_a_small_loop_loads_with_the_inputs_of_all_its_pipes(self, load_empty_library: Callable[[], str]) -> None:
        pipes = {pipe.code: pipe for pipe in _load(library_id=load_empty_library(), mthds_content=_REVIEWED_DRAFT)}

        assert set(pipes["write_draft"].needed_inputs().root) == {"topic", "audience", "notes"}
        assert set(pipes["review_draft"].needed_inputs().root) == {"draft", "topic", "audience", "notes"}
        assert _step_count() < 100

    def test_a_large_method_without_a_loop_loads(self, load_empty_library: Callable[[], str]) -> None:
        """Hundreds of sequences sharing the pipes of the level below take a small part of the budget."""
        pipes = _load(library_id=load_empty_library(), mthds_content=wide_outline(nb_levels=15, nb_pipes_per_level=20, nb_steps=5))

        assert len(pipes) > 300
        assert set(pipes[0].needed_inputs().root) == {"note"}
        assert _step_count() * 10 < get_config().interpreter.method_limits.max_needed_inputs_walk_steps

    def test_a_long_loop_loads(self, load_empty_library: Callable[[], str]) -> None:
        """A loop whose every pipe calls only the next one takes a small part of the budget, however long it is within reason."""
        pipes = _load(library_id=load_empty_library(), mthds_content=single_sequence_outline(depth=40, has_loop=True))

        assert set(pipes[0].needed_inputs().root) == {"note"}
        assert _step_count() * 5 < get_config().interpreter.method_limits.max_needed_inputs_walk_steps

    def test_a_method_passing_many_optional_inputs_along_loads(self, load_empty_library: Callable[[], str]) -> None:
        """Each sequence is asked whether it still gives a value without each of its inputs, which reads the inputs of the next one."""
        depth, nb_inputs = 5, 100
        mthds_content = optional_inputs_outline(depth=depth, nb_inputs=nb_inputs)
        pipes = {pipe.code: pipe for pipe in _load(library_id=load_empty_library(), mthds_content=mthds_content)}

        assert len(pipes["level_0"].needed_inputs().root) == nb_inputs
        # Reading the next sequence's inputs once for each input counts for a tenth of a step each, a small part of the budget.
        assert depth * nb_inputs * nb_inputs / 10 < _step_count() < get_config().interpreter.method_limits.max_needed_inputs_walk_steps / 10

    def test_what_a_name_may_hold_is_listed_once_however_many_ways_lead_to_it(self, load_empty_library: Callable[[], str]) -> None:
        """Conditions sharing their outcomes over many levels list each value the last pipes store, and load in a few steps."""
        depth = 40
        pipes = {pipe.code: pipe for pipe in _load(library_id=load_empty_library(), mthds_content=disagreeing_outline(depth=depth))}

        kept = pipes["side_0_0"].memory_writes()["kept"]
        assert kept.stuff_spec is None
        assert kept.disagreement is not None
        assert sorted((stored_spec.stored_by, stored_spec.stuff_spec.concept.code) for stored_spec in kept.disagreement.stored_specs) == [
            (f"outcome 'side_{side}_{depth}' of pipe 'side_{caller}_{depth - 1}'", concept_code)
            for side, concept_code in enumerate(("Text", "Remark"))
            for caller in range(2)
        ]
        assert _step_count() < 100 * depth

    def test_the_way_an_absence_took_names_each_pipe_once(self, load_empty_library: Callable[[], str]) -> None:
        """Sequences asking the level below for one value twice tell how the absence reached them once, over any number of levels."""
        depth = 40
        pipes = {pipe.code: pipe for pipe in _load(library_id=load_empty_library(), mthds_content=one_note_outline(depth=depth))}

        absence = pipes["level_0"].single_output_absence(absent_input_name="note", visited_pipes=set())
        assert absence is not None
        assert absence.chain
        assert len(absence.chain) == len(set(absence.chain))
        assert _step_count() < 100 * depth

    @pytest.mark.parametrize("make_outline", [single_sequence_outline, sequence_outline])
    def test_a_long_chain_of_sequences_loads(self, load_empty_library: Callable[[], str], make_outline: MakeOutline) -> None:
        """Walking one level takes two calls of the interpreter's stack, so a chain this long stays within the stack's limit."""
        depth = 420
        pipes = _load(library_id=load_empty_library(), mthds_content=make_outline(depth=depth, has_loop=False))

        assert len(pipes) == depth + 1
