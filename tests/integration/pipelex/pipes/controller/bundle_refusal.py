import pytest

from pipelex.base_exceptions import ValidationErrorItem
from pipelex.errors.problem import ProblemView
from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.validate_bundle import validate_bundle


async def refusal_of(*, bundle: str | list[str]) -> tuple[ValidationErrorItem, str]:
    """The one item of the verdict refusing the bundle, with the code its problem carries."""
    with pytest.raises(ValidateBundleError) as exc_info:
        await validate_bundle(mthds_contents=[bundle] if isinstance(bundle, str) else bundle)
    items = exc_info.value.validation_error_items()
    assert len(items) == 1
    problem = exc_info.value.to_problem(view=ProblemView.CALLER)
    assert problem.errors is not None
    assert len(problem.errors) == 1
    return items[0], problem.errors[0].code
