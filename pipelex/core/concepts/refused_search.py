"""What a caller reads of a value refused because the work policy refused to search it for its site's pattern.

The refusal is the value's, `input.invalid` for a run's input, whose sentence names the input and the field and nothing
else. The policy's own words, written for the caller and quoting no value, ride beside it as one item of the problem's
`errors`, of the code the policy's refusal has anywhere else, `pipelex.deployment.work_refused`. Any other broken
constraint adds no item: its reason may quote the pattern or the value.
"""

from mthds.protocol.problem.models import ProblemItem
from pydantic import ValidationError

from pipelex.errors.problem import make_location, make_problem_item
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.system.exceptions import WorkRefusedError
from pipelex.system.work_policy import WorkPlace
from pipelex.tools.typing.pydantic_utils import ValidatedType, iter_located_validation_errors


def refused_search_item(*, reason: str, advice: str, input_name: str | None, field: str | None) -> ProblemItem:
    """The item of a value the work policy refused to search, naming the input and the field it sits at, when known."""
    return make_problem_item(
        code=PipelexErrorCode.DEPLOYMENT_WORK_REFUSED,
        params={"place": WorkPlace.PATTERN_SEARCH, "reason": reason, "advice": advice},
        location=make_location(input_name=input_name, field=field),
    )


def refused_search_items_of(*, validation_error: ValidationError, validated_type: ValidatedType | None, input_name: str | None) -> list[ProblemItem]:
    """The item of the first field of a refused value the work policy refused to search, alone in its list; empty when none.

    A constrained field's validator raises from the policy's refusal (`contract_fact_projection.constrained_annotation`),
    and pydantic keeps what the validator raised, so the refusal is read from there, never from a message. One item is
    given however many fields were refused, since each would say the same of the same limit.
    """
    for located_error in iter_located_validation_errors(validation_error=validation_error, validated_type=validated_type):
        raised = located_error.error.get("ctx", {}).get("error")
        work_refusal = raised.__cause__ if isinstance(raised, BaseException) else None
        if isinstance(work_refusal, WorkRefusedError):
            return [refused_search_item(reason=work_refusal.reason, advice=work_refusal.advice, input_name=input_name, field=located_error.location)]
    return []
