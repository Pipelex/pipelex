"""What a batch asks of the pipe it runs, checked when the method loads.

A batch takes three forms, a `PipeBatch`, a `PipeSequence` step's `batch_over` and a `PipeParallel` branch's, and each hands its
pipe one item of a list per run. What that implies about the pipe's declared item, and about its declared output, is written here
once, so the three forms give the same verdict.

These checks belong to a pipe's validation with the library, never to its static validation: `SubPipe.run_pipe` builds a
`PipeBatch` of its own for every batched step and branch, whose list and output state no multiplicity.
"""

from typing import TYPE_CHECKING

from mthds.protocol.problem.registry import MethodOptionalUnhandledSite

from pipelex.core.pipes.exceptions import PipeValidationError
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.validation_error_types import PipeValidationErrorType

if TYPE_CHECKING:
    from pipelex.pipe_machinery.pipe_abstract import PipeAbstract
    from pipelex.pipe_run.pipe_run_params import BatchParams


def batched_pipe_refusal(
    *, calling_pipe: "PipeAbstract", batch_label: str, batched_pipe: "PipeAbstract", batch_params: "BatchParams"
) -> PipeValidationError | None:
    """The refusal of a batch for what the pipe it runs declares, `None` when that pipe can be batched.

    Args:
        calling_pipe: The pipe holding the batch, which the refusal is located at.
        batch_label: How the message names the batch within the calling pipe, e.g. "step 2".
        batched_pipe: The pipe the batch runs on each item.
        batch_params: The batch's list and item names.
    """
    return listed_item_refusal(
        calling_pipe=calling_pipe, batch_label=batch_label, batched_pipe=batched_pipe, batch_params=batch_params
    ) or tolerant_result_refusal(calling_pipe=calling_pipe, batch_label=batch_label, batched_pipe=batched_pipe, batch_params=batch_params)


def tolerant_result_refusal(
    *, calling_pipe: "PipeAbstract", batch_label: str, batched_pipe: "PipeAbstract", batch_params: "BatchParams"
) -> PipeValidationError | None:
    """The refusal of a batch whose pipe declares its output `??`, `None` when it does not.

    A batch leaves an absent result out of its list, and a list has no way yet to say that one of its items failed, so the
    failure `??` tolerates would disappear. The refusal reads the declaration alone, so it holds as well when the batch asks the
    pipe for several items, a run in which the marker tolerates nothing.

    Args:
        calling_pipe: The pipe holding the batch, which the refusal is located at.
        batch_label: How the message names the batch within the calling pipe, e.g. "step 2".
        batched_pipe: The pipe the batch runs on each item.
        batch_params: The batch's list and item names.

    Returns:
        ``OPTIONAL_NOT_HANDLED`` at the site ``batch_result``, naming the batched pipe and both ways out, or `None`.
    """
    if not batched_pipe.output.presence.is_tolerant:
        return None
    declared_ref = batched_pipe.output.to_bundle_representation(relative_to_domain=batched_pipe.domain_code)
    single_ref = StuffSpec(concept=batched_pipe.output.concept).to_bundle_representation(relative_to_domain=batched_pipe.domain_code)
    msg = (
        f"In pipe '{calling_pipe.code}', {batch_label} runs pipe '{batched_pipe.code}' on each item of '{batch_params.input_list_label}', but "
        f"that pipe declares its output '{declared_ref}', which tolerates its failures, and the list a batch returns cannot show the items "
        f"that failed. Declare the output of '{batched_pipe.code}' '{single_ref}', or '{single_ref}?' when it may give nothing, so that the "
        "failure of an item fails the run."
    )
    return PipeValidationError(
        message=msg,
        error_type=PipeValidationErrorType.OPTIONAL_NOT_HANDLED,
        domain_code=calling_pipe.domain_code,
        pipe_code=calling_pipe.code,
        provided_concept_code=batched_pipe.output.concept.concept_ref,
    ).with_params(input=batched_pipe.code, site=MethodOptionalUnhandledSite.BATCH_RESULT)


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
