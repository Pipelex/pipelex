"""What a batch refuses when the method loads: a batch item its pipe declares as a list, in the three forms of batch, and a
`PipeBatch` whose declared list or output contradicts its branch pipe.
"""

from collections.abc import Callable
from typing import TYPE_CHECKING

import pytest
from mthds.protocol.problem.registry import CoreCode

from pipelex.errors.problem import ProblemView
from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.validate_bundle import validate_bundle
from pipelex.validation_error_types import PipeValidationErrorType

if TYPE_CHECKING:
    from pipelex.base_exceptions import ValidationErrorItem

_DEPOT_PIPES = """
domain = "depot_batches"
description = "Batches over the parcels of a depot"
main_pipe = "main"

[concept.Parcel]
description = "A parcel received at the depot"

[concept.Parcel.structure]
weight = { type = "number", description = "The weight, in kilograms", required = true }

[concept.FragileParcel]
description = "A parcel the depot handles with care"
refines = "Parcel"

[pipe.label_parcel]
type = "PipeLLM"
description = "Writes the label of a parcel"
inputs = { parcel = "Parcel" }
output = "Text"
prompt = "Label $parcel"

[pipe.describe_anything]
type = "PipeLLM"
description = "Describes whatever it is given"
inputs = { parcel = "Anything" }
output = "Text"
prompt = "Describe $parcel"

[pipe.pack_parcel]
type = "PipeLLM"
description = "Packs a parcel with care"
inputs = { parcel = "Parcel" }
output = "FragileParcel"
prompt = "Pack $parcel"

[pipe.split_parcel]
type = "PipeLLM"
description = "Splits a parcel into smaller ones"
inputs = { parcel = "Parcel" }
output = "Parcel[]"
prompt = "Split $parcel"

[pipe.split_in_three]
type = "PipeLLM"
description = "Splits a parcel into three smaller ones"
inputs = { parcel = "Parcel" }
output = "Parcel[3]"
prompt = "Split $parcel"

[pipe.route_parcel]
type = "PipeCondition"
description = "Labels or packs a parcel"
inputs = { parcel = "Parcel" }
output = "Anything"
expression = "'label'"
default_outcome = "fail"

[pipe.route_parcel.outcomes]
label = "label_parcel"
pack = "pack_parcel"
"""

_WEIGH_GROUP = """
[pipe.weigh_group]
type = "PipeLLM"
description = "Weighs a group of things together"
inputs = {{ group = "{item}" }}
output = "Text"
prompt = "Weigh these: $group"
"""

_GROUP_BATCHES = {
    "pipe-batch": """
[pipe.main]
type = "PipeBatch"
description = "Weighs each group"
inputs = {{ groups = "{list_input}" }}
output = "Text[]"
branch_pipe_code = "weigh_group"
input_list_name = "groups"
input_item_name = "group"
""",
    "sequence-step": """
[pipe.main]
type = "PipeSequence"
description = "Weighs each group"
inputs = {{ groups = "{list_input}" }}
output = "Text[]"
steps = [
  {{ pipe = "weigh_group", batch_over = "groups", batch_as = "group", result = "weights" }},
]
""",
    "parallel-branch": """
[pipe.main]
type = "PipeParallel"
description = "Weighs each group"
inputs = {{ groups = "{list_input}" }}
output = "Composite"
branches = [
  {{ pipe = "weigh_group", batch_over = "groups", batch_as = "group", result = "weights" }},
]
""",
}

# A batched pipe of another domain than the batch's, each domain having a concept of its own.
_WEIGHING_DOMAIN = """
domain = "weighing"
description = "Weighs what it is given"

[concept.Load]
description = "A load to weigh"

[concept.Load.structure]
bags = {{ type = "integer", description = "How many bags the load counts", required = true }}

[pipe.weigh_group]
type = "PipeLLM"
description = "Weighs a load"
inputs = {{ group = "{item}" }}
output = "Text"
prompt = "Weigh these: $group"
"""

_BATCH_LABELS = {"pipe-batch": "the batch", "sequence-step": "step 1", "parallel-branch": "branch 'weights'"}


def _group_bundle(*, form: str, item: str, list_input: str) -> str:
    return _DEPOT_PIPES + _WEIGH_GROUP.format(item=item) + _GROUP_BATCHES[form].format(list_input=list_input)


def _pipe_batch_bundle(*, branch: str, list_input: str, output: str, extra_pipes: str = "", code: str = "main") -> str:
    return f"""{_DEPOT_PIPES}{extra_pipes}
[pipe.{code}]
type = "PipeBatch"
description = "Runs a pipe on each parcel"
inputs = {{ parcels = "{list_input}" }}
output = "{output}"
branch_pipe_code = "{branch}"
input_list_name = "parcels"
input_item_name = "parcel"
"""


def _foreign_batch_bundles(*, form: str, item: str, list_input: str) -> list[str]:
    """The batch of `form` over a pipe of the domain `weighing`, which reads each item as `item`."""
    batch = _GROUP_BATCHES[form].format(list_input=list_input).replace('"weigh_group"', '"weighing.weigh_group"')
    return [_DEPOT_PIPES + batch, _WEIGHING_DOMAIN.format(item=item)]


async def _refusal(*, bundle: str | list[str]) -> "tuple[ValidationErrorItem, str]":
    """The one item of the verdict refusing the bundle, with the code its problem carries."""
    with pytest.raises(ValidateBundleError) as exc_info:
        await validate_bundle(mthds_contents=[bundle] if isinstance(bundle, str) else bundle)
    items = exc_info.value.validation_error_items()
    assert len(items) == 1
    problem = exc_info.value.to_problem(view=ProblemView.CALLER)
    assert problem.errors is not None
    assert len(problem.errors) == 1
    return items[0], problem.errors[0].code


@pytest.mark.asyncio(loop_scope="class")
class TestPipeBatchLoadRefusals:
    @pytest.mark.parametrize("form", list(_GROUP_BATCHES))
    @pytest.mark.parametrize(("item", "single_item"), [("Text[]", "Text"), ("Text[3]", "Text"), ("Anything[]", "Anything"), ("Parcel[]", "Parcel")])
    async def test_an_item_declared_as_a_list_is_refused(self, load_empty_library: Callable[[], str], form: str, item: str, single_item: str) -> None:
        """Each form refuses it at the calling pipe, with both ways out and no suggested fix, since neither is a mechanical edit."""
        load_empty_library()
        list_input = "Text[]" if item == "Anything[]" else f"{single_item}[]"

        refusal, error_code = await _refusal(bundle=_group_bundle(form=form, item=item, list_input=list_input))

        assert refusal.error_type == PipeValidationErrorType.INPUT_STUFF_SPEC_MISMATCH
        assert error_code == CoreCode.METHOD_INPUT_CONCEPT_MISMATCH
        assert refusal.pipe_code == "main"
        assert refusal.suggested_fix is None
        assert refusal.message == (
            f"In pipe 'main', {_BATCH_LABELS[form]} batches over 'groups' and hands pipe 'weigh_group' one item per run, as 'group', but that "
            f"pipe declares 'group' as '{item}', a list. Declare 'group' as '{single_item}' in pipe 'weigh_group', or batch a sequence that does "
            "the whole work for one item."
        )

    @pytest.mark.parametrize("form", list(_GROUP_BATCHES))
    @pytest.mark.parametrize(
        ("item", "list_input"), [("Text", "Text[]"), ("Text[1]", "Text[]"), ("Anything", "Text[]"), ("Dynamic", "Parcel[]"), ("Parcel", "Parcel[]")]
    )
    async def test_an_item_declared_as_one_value_loads(self, load_empty_library: Callable[[], str], form: str, item: str, list_input: str) -> None:
        load_empty_library()

        result = await validate_bundle(mthds_contents=[_group_bundle(form=form, item=item, list_input=list_input)])

        assert "main" in {pipe.code for pipe in result.pipes}

    @pytest.mark.parametrize(
        ("bundle", "error_type", "error_code", "message"),
        [
            pytest.param(
                _pipe_batch_bundle(branch="label_parcel", list_input="Text[]", output="Text[]"),
                PipeValidationErrorType.INPUT_STUFF_SPEC_MISMATCH,
                CoreCode.METHOD_INPUT_CONCEPT_MISMATCH,
                (
                    "PipeBatch 'main' batches over 'parcels', which it declares as 'Text[]', but pipe 'label_parcel' reads each item, 'parcel', as "
                    "'Parcel'. Declare 'parcel' as 'Text' in pipe 'label_parcel', or declare 'parcels' as 'Parcel[]'."
                ),
                id="a-list-of-another-concept",
            ),
            pytest.param(
                # As a sequence batching over a list it declares itself: nothing says an `Anything` the caller gives is a `Parcel`.
                _pipe_batch_bundle(branch="label_parcel", list_input="Anything[]", output="Text[]"),
                PipeValidationErrorType.INPUT_STUFF_SPEC_MISMATCH,
                CoreCode.METHOD_INPUT_CONCEPT_MISMATCH,
                "PipeBatch 'main' batches over 'parcels', which it declares as 'Anything[]', but pipe 'label_parcel' reads each item",
                id="a-list-of-anything-read-as-a-concept",
            ),
            pytest.param(
                _pipe_batch_bundle(branch="label_parcel", list_input="Parcel", output="Text[]"),
                PipeValidationErrorType.INPUT_STUFF_SPEC_MISMATCH,
                CoreCode.METHOD_INPUT_CONCEPT_MISMATCH,
                (
                    "PipeBatch 'main' batches over 'parcels', which it declares as a single 'Parcel', not a list: a batch runs its pipe once per "
                    "item of a list. Declare 'parcels' as 'Parcel[]', or run pipe 'label_parcel' on the value itself, without a batch."
                ),
                id="a-list-input-that-is-one-value",
            ),
            pytest.param(
                _pipe_batch_bundle(branch="label_parcel", list_input="Parcel[]", output="Text"),
                PipeValidationErrorType.INADEQUATE_OUTPUT_MULTIPLICITY,
                CoreCode.METHOD_OUTPUT_MULTIPLICITY_MISMATCH,
                (
                    "PipeBatch 'main' declares its output as 'Text', but a batch stores an open list, whose length depends on the list it batches "
                    "over. Declare its output as 'Text[]'."
                ),
                id="one-value-as-the-output",
            ),
            pytest.param(
                _pipe_batch_bundle(branch="label_parcel", list_input="Parcel[3]", output="Text[3]"),
                PipeValidationErrorType.INADEQUATE_OUTPUT_MULTIPLICITY,
                CoreCode.METHOD_OUTPUT_MULTIPLICITY_MISMATCH,
                "PipeBatch 'main' declares its output as 'Text[3]', but a batch stores an open list",
                id="a-fixed-count-as-the-output",
            ),
            pytest.param(
                _pipe_batch_bundle(branch="split_in_three", list_input="Parcel[]", output="Parcel[3]"),
                PipeValidationErrorType.INADEQUATE_OUTPUT_MULTIPLICITY,
                CoreCode.METHOD_OUTPUT_MULTIPLICITY_MISMATCH,
                "PipeBatch 'main' declares its output as 'Parcel[3]', but a batch stores an open list",
                id="the-fixed-count-of-the-branch-pipe-as-the-output",
            ),
            pytest.param(
                _pipe_batch_bundle(branch="label_parcel", list_input="Parcel[]", output="Parcel"),
                PipeValidationErrorType.INADEQUATE_OUTPUT_MULTIPLICITY,
                CoreCode.METHOD_OUTPUT_MULTIPLICITY_MISMATCH,
                "Declare its output as 'Text[]'.",
                id="one-value-of-another-concept-as-the-output",
            ),
            pytest.param(
                # The declared concept is one the branch pipe's refines, so the remedy keeps it and changes the count alone.
                _pipe_batch_bundle(branch="pack_parcel", list_input="Parcel[]", output="Parcel"),
                PipeValidationErrorType.INADEQUATE_OUTPUT_MULTIPLICITY,
                CoreCode.METHOD_OUTPUT_MULTIPLICITY_MISMATCH,
                "Declare its output as 'Parcel[]'.",
                id="one-value-of-the-parent-concept-as-the-output",
            ),
            pytest.param(
                _pipe_batch_bundle(branch="label_parcel", list_input="Parcel[]", output="Parcel[]"),
                PipeValidationErrorType.INADEQUATE_OUTPUT_CONCEPT,
                CoreCode.METHOD_OUTPUT_CONCEPT_MISMATCH,
                (
                    "PipeBatch 'main' declares its output as 'Parcel[]', but its branch pipe 'label_parcel' gives 'Text', which a batch gathers as "
                    "'Text[]'. Declare the batch's output as 'Text[]', or batch a pipe giving 'Parcel'."
                ),
                id="an-output-of-another-concept",
            ),
            pytest.param(
                # As a sequence ending with the condition: what a pipe declaring `Anything` gives is not known to be a `Text`.
                _pipe_batch_bundle(branch="route_parcel", list_input="Parcel[]", output="Text[]"),
                PipeValidationErrorType.INADEQUATE_OUTPUT_CONCEPT,
                CoreCode.METHOD_OUTPUT_CONCEPT_MISMATCH,
                "PipeBatch 'main' declares its output as 'Text[]', but its branch pipe 'route_parcel' gives 'Anything'",
                id="a-branch-giving-anything-as-a-concept",
            ),
        ],
    )
    async def test_a_pipe_batch_contradicting_its_branch_pipe_is_refused(
        self,
        load_empty_library: Callable[[], str],
        bundle: str,
        error_type: PipeValidationErrorType,
        error_code: CoreCode,
        message: str,
    ) -> None:
        load_empty_library()

        refusal, refused_code = await _refusal(bundle=bundle)

        assert refusal.error_type == error_type
        assert refused_code == error_code
        assert refusal.pipe_code == "main"
        assert refusal.suggested_fix is None
        assert message in refusal.message

    @pytest.mark.parametrize(
        "bundle",
        [
            pytest.param(_pipe_batch_bundle(branch="label_parcel", list_input="Parcel[]", output="Text[]"), id="the-concepts-of-its-branch-pipe"),
            pytest.param(_pipe_batch_bundle(branch="label_parcel", list_input="Parcel[3]", output="Text[]"), id="a-list-of-a-fixed-count"),
            pytest.param(_pipe_batch_bundle(branch="label_parcel", list_input="FragileParcel[]", output="Text[]"), id="a-list-of-a-refining-concept"),
            pytest.param(
                _pipe_batch_bundle(branch="pack_parcel", list_input="Parcel[]", output="Parcel[]"), id="an-output-the-branch-concept-refines"
            ),
            pytest.param(_pipe_batch_bundle(branch="describe_anything", list_input="Parcel[]", output="Text[]"), id="an-item-read-as-anything"),
            pytest.param(_pipe_batch_bundle(branch="label_parcel", list_input="Parcel[]", output="Anything[]"), id="an-output-of-anything"),
            pytest.param(_pipe_batch_bundle(branch="route_parcel", list_input="Parcel[]", output="Anything[]"), id="a-branch-giving-anything"),
            pytest.param(_pipe_batch_bundle(branch="label_parcel", list_input="Dynamic[]", output="Text[]"), id="a-list-of-dynamic"),
            pytest.param(_pipe_batch_bundle(branch="split_parcel", list_input="Parcel[]", output="Parcel[]"), id="a-branch-giving-a-list"),
            pytest.param(_pipe_batch_bundle(branch="split_in_three", list_input="Parcel[]", output="Parcel[]"), id="a-branch-giving-a-fixed-count"),
        ],
    )
    async def test_a_pipe_batch_agreeing_with_its_branch_pipe_loads_and_dry_runs(self, load_empty_library: Callable[[], str], bundle: str) -> None:
        load_empty_library()

        result = await validate_bundle(mthds_contents=[bundle])

        assert "main" in {pipe.code for pipe in result.pipes}

    @pytest.mark.parametrize("form", list(_GROUP_BATCHES))
    @pytest.mark.parametrize(("item", "single_item"), [("Load[]", "Load"), ("depot_batches.Parcel[]", "depot_batches.Parcel")])
    async def test_a_listed_item_is_named_as_its_own_bundle_writes_it(
        self, load_empty_library: Callable[[], str], form: str, item: str, single_item: str
    ) -> None:
        """The declaration quoted, and the one advised, belong to the batched pipe's bundle: its own concepts bare, others qualified."""
        load_empty_library()

        list_input = "weighing.Load[]" if single_item == "Load" else "Parcel[]"
        refusal, _ = await _refusal(bundle=_foreign_batch_bundles(form=form, item=item, list_input=list_input))

        assert refusal.pipe_code == "main"
        assert f"but that pipe declares 'group' as '{item}', a list. Declare 'group' as '{single_item}' in pipe 'weigh_group'" in refusal.message

    @pytest.mark.parametrize("form", ["pipe-batch", "sequence-step"])
    async def test_the_item_to_declare_is_named_as_the_batched_pipes_bundle_writes_it(self, load_empty_library: Callable[[], str], form: str) -> None:
        """The list's concept is the batch's own, so the batched pipe's bundle names it qualified; the rest is the batch's to write."""
        load_empty_library()
        # A sequence whose step stores the list is checked against the flow; one declaring it is first asked for the step's need.
        bundles = _foreign_batch_bundles(form=form, item="Load", list_input="Parcel[]")
        if form == "sequence-step":
            bundles[0] = (
                bundles[0]
                .replace('inputs = { groups = "Parcel[]" }', 'inputs = { parcel = "Parcel" }')
                .replace("steps = [\n", 'steps = [\n  { pipe = "split_parcel", result = "groups" },\n')
            )

        refusal, _ = await _refusal(bundle=bundles)

        assert "'group', as 'weighing.Load'. Declare 'group' as 'depot_batches.Parcel' in pipe 'weigh_group'" in refusal.message
        assert "'weighing.Load" in refusal.message.split("in pipe 'weigh_group'", maxsplit=1)[1]

    @pytest.mark.parametrize("sequence_output", ["Text[]", "Text"])
    async def test_a_pipe_batch_declaring_one_value_is_refused_before_the_sequences_calling_it(
        self, load_empty_library: Callable[[], str], sequence_output: str
    ) -> None:
        """Those sequences are checked against the batch's declaration, so judged first they would be told to declare one value too."""
        load_empty_library()
        calling_sequences = f"""
[pipe.main]
type = "PipeSequence"
description = "Labels the parcels, through another sequence"
inputs = {{ parcels = "Parcel[]" }}
output = "Text[]"
steps = [
  {{ pipe = "label_all", result = "labels" }},
]

[pipe.label_all]
type = "PipeSequence"
description = "Labels the parcels"
inputs = {{ parcels = "Parcel[]" }}
output = "{sequence_output}"
steps = [
  {{ pipe = "label_each", result = "labels" }},
]
"""

        refusal, _ = await _refusal(
            bundle=_pipe_batch_bundle(branch="label_parcel", list_input="Parcel[]", output="Text", extra_pipes=calling_sequences, code="label_each")
        )

        assert refusal.pipe_code == "label_each"
        assert refusal.error_type == PipeValidationErrorType.INADEQUATE_OUTPUT_MULTIPLICITY

    async def test_a_refused_branch_pipe_is_reported_before_the_batch_running_it(self, load_empty_library: Callable[[], str]) -> None:
        """A batch is judged against its branch pipe's declaration, so a branch pipe whose own declaration is wrong comes first,
        with the fix that also settles the batch.
        """
        load_empty_library()
        # The batch is declared before its branch pipe, which declares a `Text` while its last step gives a `FragileParcel`.
        bundle = (
            _pipe_batch_bundle(branch="pack_through_a_sequence", list_input="Parcel[]", output="FragileParcel[]")
            + """
[pipe.pack_through_a_sequence]
type = "PipeSequence"
description = "Packs a parcel with care"
inputs = { parcel = "Parcel" }
output = "Text"
steps = [
  { pipe = "pack_parcel", result = "packed" },
]
"""
        )

        refusal, _ = await _refusal(bundle=bundle)

        assert refusal.pipe_code == "pack_through_a_sequence"
        assert refusal.error_type == PipeValidationErrorType.INADEQUATE_OUTPUT_CONCEPT
        assert refusal.suggested_fix is not None
