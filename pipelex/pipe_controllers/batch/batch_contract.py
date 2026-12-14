"""What a batch asks of the pipe it runs, checked when the method loads.

A batch takes three forms, a `PipeBatch`, a `PipeSequence` step's `batch_over` and a `PipeParallel` branch's, and each hands its
pipe one item of a list per run. What that implies about the pipe's declared item is written here once, so the three forms give
the same verdict.

These checks belong to a pipe's validation with the library, never to its static validation: `SubPipe.run_pipe` builds a
`PipeBatch` of its own for every batched step and branch, whose list and output state no multiplicity.
"""

from typing import TYPE_CHECKING

from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.pipes.exceptions import PipeValidationError
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.interpreter_hub import get_concept_library
from pipelex.validation_error_types import PipeValidationErrorType

if TYPE_CHECKING:
    from pipelex.core.concepts.concept import Concept
    from pipelex.pipe_machinery.pipe_abstract import PipeAbstract
    from pipelex.pipe_run.pipe_run_params import BatchParams


def listed_item_refusal(
    *, calling_pipe: "PipeAbstract", batch_label: str, batched_pipe: "PipeAbstract", batch_params: "BatchParams"
) -> PipeValidationError | None:
    """The refusal of a batch whose pipe declares the batch item as a list, `None` when it declares one value.

    It reads the batched pipe's declaration alone, so it holds whatever the list is: one the typed flow cannot type, and one
    whose items are read as `Anything` or `Dynamic`, whose concept no check compares. An item the pipe does not declare is
    another refusal's to make.

    Args:
        calling_pipe: The pipe holding the batch, which the refusal is located at.
        batch_label: How the message names the batch within the calling pipe, e.g. "step 2".
        batched_pipe: The pipe the batch runs on each item.
        batch_params: The batch's list and item names.

    Returns:
        ``INPUT_STUFF_SPEC_MISMATCH`` naming the batched pipe and its item, with both ways out, or `None`.
    """
    item_name = batch_params.input_item_stuff_name
    item_spec = batched_pipe.inputs.root.get(item_name)
    if item_spec is None or not item_spec.is_multiple():
        return None
    declared_ref = StuffSpec(concept=item_spec.concept, multiplicity=item_spec.multiplicity).to_bundle_representation(
        relative_to_domain=calling_pipe.domain_code
    )
    single_ref = StuffSpec(concept=item_spec.concept).to_bundle_representation(relative_to_domain=calling_pipe.domain_code)
    msg = (
        f"In pipe '{calling_pipe.code}', {batch_label} batches over '{batch_params.input_list_label}' and hands pipe '{batched_pipe.code}' one "
        f"item per run, as '{item_name}', but that pipe declares '{item_name}' as '{declared_ref}', a list. Declare '{item_name}' as "
        f"'{single_ref}' in pipe '{batched_pipe.code}', or batch a sequence that does the whole work for one item."
    )
    return PipeValidationError(
        message=msg,
        error_type=PipeValidationErrorType.INPUT_STUFF_SPEC_MISMATCH,
        domain_code=calling_pipe.domain_code,
        pipe_code=calling_pipe.code,
        variable_names=[item_name],
        provided_concept_code=item_spec.concept.concept_ref,
        required_concept_codes=[item_spec.concept.concept_ref],
    ).with_params(pipe=batched_pipe.code, input=item_name, declared=declared_ref, expected=[single_ref])


def is_list_readable_by_item(*, list_concept: "Concept", item_concept: "Concept") -> bool:
    """Whether the items of a list of `list_concept` satisfy a batched pipe reading each one as `item_concept`.

    An item read as `Anything` or `Dynamic` takes any value, and a refining concept satisfies the one it refines.
    """
    if item_concept.code in {NativeConceptCode.DYNAMIC, NativeConceptCode.ANYTHING}:
        return True
    return get_concept_library().is_compatible(tested_concept=list_concept, wanted_concept=item_concept)
