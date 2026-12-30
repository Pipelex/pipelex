"""What a batch asks of the pipe it runs, checked when the method loads.

A batch takes three forms, a `PipeBatch`, a `PipeSequence` step's `batch_over` and a `PipeParallel` branch's, and each hands its
pipe one item of a list per run. What that implies about the pipe's declared item, and about its declared output, is written here
once, so the three forms give the same verdict. So is what the list a batch gives is taken as (`batch_result_spec`).

These checks belong to a pipe's validation with the library, never to its static validation: `SubPipe.run_pipe` builds a
`PipeBatch` of its own for every batched step and branch, whose list and output state no multiplicity.
"""

from typing import TYPE_CHECKING

from pipelex.core.pipes.exceptions import PipeValidationError
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.validation_error_types import PipeValidationErrorType

if TYPE_CHECKING:
    from pipelex.pipe_machinery.pipe_abstract import PipeAbstract
    from pipelex.pipe_run.pipe_run_params import BatchParams


def batch_result_spec(*, batched_pipe: "PipeAbstract", batch_params: "BatchParams", may_batch_over_failed_items: bool) -> StuffSpec:
    """The spec of the list a batch gives, as validation takes it: an open list of what its pipe gives, `X?[]` when it may hold
    failed items.

    A pipe giving one value leaves one slot per item. A slot may hold a failure when the pipe tolerates its own (`??`), or when
    the batched list may hold failed items and the pipe reads its item through a plain input, since such an item is skipped and its
    gap keeps the reason. The lists of a pipe giving a list are joined with the gaps they hold (spec: mthds-format.md, "Which lists
    may have gaps"). A list that may only have ordinary gaps, as of a pipe declared `X?`, is an `X[]`: it may be given as one.

    Args:
        batched_pipe: The pipe the batch runs on each item.
        batch_params: The batch's list and item names.
        may_batch_over_failed_items: Whether the batched list may hold failed items.
    """
    may_hold_failed_items: bool
    if batched_pipe.output.is_multiple():
        may_hold_failed_items = batched_pipe.output.optional_items
    else:
        item_spec = batched_pipe.inputs.root.get(batch_params.input_item_stuff_name)
        is_item_read_plainly = item_spec is not None and item_spec.presence.is_plain
        may_hold_failed_items = batched_pipe.output.presence.is_tolerant or (may_batch_over_failed_items and is_item_read_plainly)
    return StuffSpec(concept=batched_pipe.output.concept, multiplicity=True, optional_items=may_hold_failed_items)


def failed_items_source(*, batched_pipe: "PipeAbstract", batch_label: str) -> str:
    """Why the list a batch gives may hold failed items, as a message says it after naming the list."""
    declared_ref = batched_pipe.output.to_bundle_representation(relative_to_domain=batched_pipe.domain_code)
    if batched_pipe.output.optional_items or batched_pipe.output.presence.is_tolerant:
        return f"{batch_label} runs pipe '{batched_pipe.code}' on each item, and that pipe declares its output '{declared_ref}'"
    return f"{batch_label} runs pipe '{batched_pipe.code}' over a list that may hold failed items, and skips each of them"


def batched_pipe_refusal(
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
    # Written as in the batched pipe's bundle, which declares the item and which the advice has its author change.
    declared_ref = StuffSpec(concept=item_spec.concept, multiplicity=item_spec.multiplicity).to_bundle_representation(
        relative_to_domain=batched_pipe.domain_code
    )
    single_ref = StuffSpec(concept=item_spec.concept).to_bundle_representation(relative_to_domain=batched_pipe.domain_code)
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
