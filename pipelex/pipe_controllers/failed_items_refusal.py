"""The refusal of a list that may hold failed items where it leaves a controller that does not declare it `X?[]`.

Such a list goes on only where its reader can see that an item is missing, as a single value that may be absent does. Validation
reads it on the spec it derives for the value (`StuffSpec.optional_items`), and the sites are those of the standard (spec:
mthds-format.md, "Lists With Gaps"). At the run, a failed item that reaches a list given as `X[]` fails the pipe giving it
(`pipelex.pipe_run.missing_item_failure`), so what validation cannot see never goes on in silence either.
"""

from typing import TYPE_CHECKING

from pipelex.core.pipes.exceptions import PipeValidationError
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.validation_error_types import PipeValidationErrorType

if TYPE_CHECKING:
    from mthds.protocol.problem.registry import MethodOptionalUnhandledSite

    from pipelex.pipe_machinery.pipe_abstract import PipeAbstract


def make_failed_items_refusal(
    *, controller: "PipeAbstract", source: str, input_name: str, site: "MethodOptionalUnhandledSite", other_remedy: str = ""
) -> PipeValidationError:
    """The refusal of a controller whose output is a list that may hold failed items, and is not declared `X?[]`.

    Args:
        controller: The controller giving the list.
        source: Why the list may hold failed items, as a sentence without its period, e.g. "step 2 runs pipe 'make_visual' ...".
        input_name: What the refusal is about, as its problem's `input` parameter names it.
        site: The site of the standard's table.
        other_remedy: What the author may do instead of declaring the list, as a sentence, empty when there is nothing else.
    """
    declared_ref = controller.output.to_bundle_representation(relative_to_domain=controller.domain_code)
    remedy_ref = StuffSpec(concept=controller.output.concept, multiplicity=True, optional_items=True).to_bundle_representation(
        relative_to_domain=controller.domain_code
    )
    msg = (
        f"{controller.type} '{controller.code}' declares its output as '{declared_ref}', but the list it gives may hold failed items: {source}. "
        f"A reader of '{declared_ref}' could not see that an item is missing. Declare the output as '{remedy_ref}', which keeps the place of "
        f"each missing item and the reason."
    )
    if other_remedy:
        msg = f"{msg} {other_remedy}"
    return PipeValidationError(
        message=msg,
        error_type=PipeValidationErrorType.OPTIONAL_NOT_HANDLED,
        domain_code=controller.domain_code,
        pipe_code=controller.code,
        provided_concept_code=controller.output.concept.concept_ref,
    ).with_params(input=input_name, site=site)
