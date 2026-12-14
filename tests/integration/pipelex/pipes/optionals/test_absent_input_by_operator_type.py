"""A pipe taking a `?` input "runs even when the value is absent and handles absence itself", whatever its operator type:
a method where that cannot hold is refused when it loads, and none ends as the runtime's own fault, `runtime.unexpected`.
"""

import pytest
from mthds.protocol.problem.registry import CoreCode

from pipelex.base_exceptions import iter_pipelex_cause_chain
from pipelex.core.memory.exceptions import WorkingMemoryStuffNotFoundError
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.stuffs.text_content import TextContent
from pipelex.pipe_machinery.pipe_blueprint import PipeCategory, PipeType
from pipelex.pipeline.exceptions import PipelineExecutionError, ValidateBundleError
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.pipeline.validate_bundle import validate_bundle
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.system.registries.func_registry import pipe_func
from tests.integration.pipelex.pipes.optionals.cases import AbsentInputCase, AbsentInputCases

_PIPE_CODE = "handle_parcel"
_OPTIONAL_INPUT_NAME = AbsentInputCases.OPTIONAL_INPUT_NAME


class AbsentInputCrashError(Exception):
    """The run reached the absent input as if it had to hold a value, and ended as `runtime.unexpected`.

    Raised for that one cause, so a known offender's expected failure tolerates no other.
    """


@pipe_func()
def describe_maybe(working_memory: WorkingMemory) -> TextContent:
    maybe_stuff = working_memory.get_optional_stuff(name=_OPTIONAL_INPUT_NAME)
    return TextContent(text="nothing" if maybe_stuff is None else maybe_stuff.as_text.require_text())


def _make_bundle(*, case: AbsentInputCase, is_marked_optional: bool) -> str:
    inputs = ", ".join(
        f'{input_name} = "{concept_spec if is_marked_optional else concept_spec.removesuffix("?")}"'
        for input_name, concept_spec in case.inputs.items()
    )
    return f"""
domain      = "parcel_counter"
description = "Handling a parcel whose sender may have left something out"
main_pipe   = "{_PIPE_CODE}"
{AbsentInputCases.CONCEPTS}
[pipe.{_PIPE_CODE}]
type        = "{case.pipe_type}"
description = "Handles a parcel"
inputs      = {{ {inputs} }}
{case.pipe_body}"""


def _case_params() -> list[object]:
    params: list[object] = []
    for case in AbsentInputCases.ALL:
        marks = (
            [pytest.mark.xfail(strict=True, raises=AbsentInputCrashError, reason=f"{case.known_crash_item}: {case.pipe_type} reads it as required")]
            if case.known_crash_item
            else []
        )
        params.append(pytest.param(case, id=case.topic, marks=marks))
    return params


class TestAbsentInputByOperatorType:
    def test_every_operator_type_has_a_case(self):
        """An operator type added to the language says here what it does with an absent optional input."""
        operator_types = {pipe_type for pipe_type in PipeType if pipe_type.category == PipeCategory.PIPE_OPERATOR}
        assert {case.pipe_type for case in AbsentInputCases.ALL} == operator_types, (
            "Every operator type needs a case in AbsentInputCases.ALL: a pipe of that type with an optional input, run without it"
        )

    @pytest.mark.asyncio(loop_scope="class")
    @pytest.mark.parametrize("case", _case_params())
    async def test_an_absent_optional_input_is_refused_at_load_or_handled_by_the_run(self, case: AbsentInputCase):
        # The same pipe without the marker is valid, so a refusal below can only be about the marker.
        assert (await validate_bundle(mthds_contents=[_make_bundle(case=case, is_marked_optional=False)])).pipes

        bundle = _make_bundle(case=case, is_marked_optional=True)
        load_refusal: ValidateBundleError | None = None
        try:
            await validate_bundle(mthds_contents=[bundle])
        except ValidateBundleError as exc:
            load_refusal = exc
        if load_refusal is not None:
            assert f"'{_OPTIONAL_INPUT_NAME}'" in str(load_refusal), f"The refusal does not name the optional input: {load_refusal}"
            return

        run_mode = PipeRunMode.LIVE if case.runs_live else PipeRunMode.DRY
        try:
            response = await PipelexMTHDSProtocol(pipe_run_mode=run_mode).execute(mthds_contents=[bundle], inputs=case.given_inputs)
        except PipelineExecutionError as exc:
            is_absent_input_missed = any(
                isinstance(cause, WorkingMemoryStuffNotFoundError) and cause.variable_name == _OPTIONAL_INPUT_NAME
                for cause in iter_pipelex_cause_chain(exc)
            )
            if exc.resolve_error_code() == CoreCode.RUNTIME_UNEXPECTED and is_absent_input_missed:
                msg = f"A {case.pipe_type} whose input '{_OPTIONAL_INPUT_NAME}' is optional crashes when it is absent: {exc}"
                raise AbsentInputCrashError(msg) from exc
            raise

        working_memory = response.pipe_output.working_memory
        assert working_memory.get_optional_main_stuff() is not None
        # The input really was absent, so the run completed without it.
        assert working_memory.get_optional_stuff(name=_OPTIONAL_INPUT_NAME) is None
        assert working_memory.get_optional_absence(name=_OPTIONAL_INPUT_NAME) is not None
