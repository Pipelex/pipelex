"""Which failures an output declared `??` tolerates: decided on the code alone, and never when a refusal or an end of the run hides below it."""

import asyncio
from functools import partial

import pytest
from mthds.protocol.problem.registry import CORE_CODE_SPECS, CoreCode
from typing_extensions import override

from pipelex.base_exceptions import PipelexError, PipelexUnexpectedError
from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.core.pipes.variable_multiplicity import AuthoredPresence, VariableMultiplicity
from pipelex.errors.error_code_declaration import ErrorCodeSet
from pipelex.errors.error_codes import error_code_spec
from pipelex.errors.problem import PipelexProblem, ProblemView
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.pipe_operators.func.exceptions import PipeFuncRaisedError
from pipelex.pipe_run.exceptions import PipeRouterError
from pipelex.pipe_run.pipe_run_params_factory import PipeRunParamsFactory
from pipelex.pipe_run.tolerable_failure import declares_tolerance, is_tolerable_failure, mark_request_refusal
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.tools.misc.async_utils import gather_bounded
from pipelex.tools.network.exceptions import SsrfBlockedError

_ALL_CODES = (*CoreCode, *PipelexErrorCode)


class _AnyCodeError(PipelexError):
    """An error whose raise site may choose any registered code."""

    error_code = ErrorCodeSet(default=CoreCode.RUNTIME_UNEXPECTED, others=tuple(code for code in _ALL_CODES if code != CoreCode.RUNTIME_UNEXPECTED))


class _CarrierError(PipelexError):
    """Carries a problem recovered across a transport boundary, as a host's carrier does."""

    error_code = CoreCode.RUNTIME_UNEXPECTED

    def __init__(self, *, problem: PipelexProblem):
        super().__init__("recovered")
        self.problem = problem

    @override
    def recovered_problem(self) -> PipelexProblem | None:
        return self.problem


def _failure(code: CoreCode | PipelexErrorCode) -> PipelexError:  # kw-only: ignore
    return _AnyCodeError("the failure").with_error_code(code)


def _located_failure(code: CoreCode | PipelexErrorCode) -> PipelexError:  # kw-only: ignore
    failure = _failure(code)
    located = PipeRouterError.make_located(
        failure=failure, run_mode=PipeRunMode.LIVE, pipe_code="branch", output_name=None, pipe_stack=["main", "branch"]
    )
    return _raised_from(failure, error=located)


def _raised_from(cause: BaseException, *, error: PipelexError) -> PipelexError:  # kw-only: ignore
    error.__cause__ = cause
    return error


def _raised_while_handling(context: BaseException, *, error: PipelexError) -> PipelexError:  # kw-only: ignore
    error.__context__ = context
    return error


@pytest.mark.builds_problems_without_required_params(reason="builds problems from errors made by hand, for their codes alone")
class TestTolerableFailure:
    @pytest.mark.parametrize("code", _ALL_CODES)
    def test_the_registries_decide(self, code: CoreCode | PipelexErrorCode):
        assert is_tolerable_failure(error=_failure(code)) == error_code_spec(code).tolerable

    @pytest.mark.parametrize("code", _ALL_CODES)
    def test_no_code_of_a_forbidden_family_is_tolerable(self, code: CoreCode | PipelexErrorCode):
        forbidden_families = ("security.", "run.", "method.", "pipelex.security.", "pipelex.config.", "pipelex.plugin.", "pipelex.deployment.")
        if code.startswith(forbidden_families):
            assert not error_code_spec(code).tolerable

    def test_the_pipelex_codes_a_marker_tolerates(self):
        """What a run can go on without: this run's content, or a provider or a service that did not serve it."""
        assert {code for code in PipelexErrorCode if error_code_spec(code).tolerable} == {
            PipelexErrorCode.BILLING_CREDIT_EXHAUSTED,
            PipelexErrorCode.DOCGEN_CONTENT_UNPRINTABLE,
            PipelexErrorCode.DOCGEN_PRINT_TIMEOUT,
            PipelexErrorCode.DOCGEN_TEMPLATE_INPUT_UNFIT,
            PipelexErrorCode.INPUT_IMAGE_DIMENSIONS_UNSUPPORTED,
            PipelexErrorCode.INPUT_PROMPT_TOO_LARGE,
            PipelexErrorCode.PROVIDER_REQUEST_REFUSED,
            PipelexErrorCode.SANDBOX_UNAVAILABLE,
            PipelexErrorCode.STORAGE_UNAVAILABLE,
            PipelexErrorCode.STORAGE_URI_INVALID,
        }

    @pytest.mark.parametrize("code", [code for code in CoreCode if code.startswith("provider.")])
    def test_every_refusal_of_a_provider_is_tolerable(self, code: CoreCode):
        assert CORE_CODE_SPECS[code].tolerable
        assert error_code_spec(PipelexErrorCode.PROVIDER_REQUEST_REFUSED).tolerable

    def test_a_foreign_exception_is_a_fault_of_the_runtime(self):
        assert not is_tolerable_failure(error=ValueError("boom"))
        assert not is_tolerable_failure(error=PipelexUnexpectedError("ValueError"))

    def test_a_located_failure_is_decided_on_its_root_fault(self):
        failure = _failure(CoreCode.MODEL_CONTENT_REFUSED)
        located = PipeRouterError.make_located(
            failure=failure, run_mode=PipeRunMode.LIVE, pipe_code="draw", output_name=None, pipe_stack=["main", "draw"]
        )
        assert is_tolerable_failure(error=_raised_from(failure, error=located))

    def test_a_carrier_is_decided_on_the_problem_it_recovered(self):
        """Its own class declares `runtime.unexpected`, which says nothing of the failure."""
        refused = _failure(CoreCode.PROVIDER_UNAVAILABLE).to_problem(view=ProblemView.OPERATOR)
        assert is_tolerable_failure(error=_CarrierError(problem=refused))
        misconfigured = _failure(CoreCode.RUNTIME_MISCONFIGURED).to_problem(view=ProblemView.OPERATOR)
        assert not is_tolerable_failure(error=_CarrierError(problem=misconfigured))

    @pytest.mark.parametrize(
        ("topic", "hidden"),
        [
            ("a security refusal", SsrfBlockedError("refused")),
            ("a Pipelex security refusal", _failure(PipelexErrorCode.SECURITY_RESERVED_KEY)),
            ("a cancelled run", _failure(CoreCode.RUN_CANCELLED)),
            ("a run past its time limit", _failure(CoreCode.RUN_TIMED_OUT)),
            ("a stopped run", _failure(CoreCode.RUN_TERMINATED)),
            ("a cancellation", asyncio.CancelledError()),
        ],
    )
    def test_nothing_hides_a_refusal_or_the_end_of_the_run(self, topic: str, hidden: BaseException):
        wrappers = [
            _raised_from(hidden, error=PipeFuncRaisedError("raised")),
            _raised_while_handling(hidden, error=PipeFuncRaisedError("raised")),
            _raised_from(_raised_from(hidden, error=_failure(CoreCode.PROVIDER_FAILED)), error=PipeFuncRaisedError("raised")),
            _raised_from(BaseExceptionGroup("several", [ValueError("other"), hidden]), error=PipeFuncRaisedError("raised")),
        ]
        for wrapper in wrappers:
            assert not is_tolerable_failure(error=wrapper), topic

    def test_a_refusal_known_only_by_the_causes_of_a_recovered_problem_is_never_tolerated(self):
        wrapper = _raised_from(SsrfBlockedError("refused"), error=PipeFuncRaisedError("raised"))
        assert not is_tolerable_failure(error=_CarrierError(problem=wrapper.to_problem(view=ProblemView.OPERATOR)))

    def test_the_limit_of_one_call_is_no_cancellation_of_the_run(self):
        """`asyncio.timeout` ends a call by cancelling it, then turns the cancellation into a `TimeoutError`."""
        timeout = TimeoutError()
        timeout.__cause__ = asyncio.CancelledError()
        assert is_tolerable_failure(error=_raised_from(timeout, error=_failure(CoreCode.PROVIDER_TIMEOUT)))

    def test_a_refusal_of_the_request_is_never_tolerated(self):
        refusal = _failure(CoreCode.INPUT_REFERENCE_NOT_FOUND)
        assert is_tolerable_failure(error=refusal)
        mark_request_refusal(error=refusal)
        assert not is_tolerable_failure(error=refusal)
        assert not is_tolerable_failure(error=_raised_from(refusal, error=PipeFuncRaisedError("raised")))

    @pytest.mark.parametrize("error", [FileNotFoundError("gone"), ValueError("bad"), KeyError("name")])
    def test_a_builtin_exception_can_refuse_the_request(self, error: Exception):
        """The entry gate marks whatever it raises, and the mark must not raise in its place."""
        mark_request_refusal(error=error)
        assert not is_tolerable_failure(error=_raised_from(error, error=PipeFuncRaisedError("raised")))

    @pytest.mark.parametrize(
        ("topic", "sibling_code", "is_tolerated"),
        [
            ("a failure ?? tolerates", CoreCode.PROVIDER_UNAVAILABLE, True),
            ("a defect of the runtime", CoreCode.RUNTIME_UNEXPECTED, False),
            ("a mistake in the method", CoreCode.METHOD_TEMPLATE_INVALID, False),
            ("a configuration fault", PipelexErrorCode.CONFIG_INVALID, False),
        ],
    )
    @pytest.mark.parametrize("is_sibling_first", [False, True])
    @pytest.mark.asyncio
    async def test_every_branch_that_failed_must_be_tolerable(
        self, topic: str, sibling_code: CoreCode | PipelexErrorCode, is_tolerated: bool, is_sibling_first: bool
    ):
        """Only one failure of several is raised, and the outcome does not depend on which."""

        async def fail(code: CoreCode | PipelexErrorCode) -> None:
            await asyncio.sleep(0)
            raise _located_failure(code)

        codes = [CoreCode.PROVIDER_FAILED, sibling_code]
        if is_sibling_first:
            codes.reverse()
        with pytest.raises(PipeRouterError) as exc_info:
            await gather_bounded([partial(fail, code) for code in codes], max_concurrency=None)
        assert is_tolerable_failure(error=exc_info.value) == is_tolerated, topic

    @pytest.mark.parametrize("sibling", [RuntimeError("the observer"), _failure(CoreCode.PIPE_INPUT_UNRESOLVED)])
    @pytest.mark.parametrize("is_sibling_first", [False, True])
    @pytest.mark.asyncio
    async def test_a_branch_that_failed_around_its_pipe_is_not_tolerated(self, sibling: Exception, is_sibling_first: bool):
        """No router located that failure, and the run ends with it whichever of the two is raised."""

        async def fail(error: Exception) -> None:
            await asyncio.sleep(0)
            raise error

        errors: list[Exception] = [_located_failure(CoreCode.PROVIDER_FAILED), sibling]
        if is_sibling_first:
            errors.reverse()
        with pytest.raises(type(errors[0])) as exc_info:
            await gather_bounded([partial(fail, error) for error in errors], max_concurrency=None)
        assert not is_tolerable_failure(error=exc_info.value)

    @pytest.mark.asyncio
    async def test_the_raw_errors_of_calls_a_pipe_makes_together_do_not_decide(self):
        """The pipe turns them into its own code, which decides: only what no wrapper may hide counts below it."""

        async def fail() -> None:
            await asyncio.sleep(0)
            raise _failure(CoreCode.RUNTIME_UNEXPECTED)

        with pytest.raises(_AnyCodeError) as exc_info:
            await gather_bounded([fail, fail], max_concurrency=None)
        assert is_tolerable_failure(error=_raised_from(exc_info.value, error=PipeFuncRaisedError("raised")))

    def test_a_cyclic_chain_ends(self):
        outer, inner = PipeFuncRaisedError("outer"), PipeFuncRaisedError("inner")
        outer.__cause__, inner.__cause__ = inner, outer
        assert is_tolerable_failure(error=outer)

    @pytest.mark.parametrize(
        ("topic", "presence", "multiplicity", "asked", "run_mode", "expected"),
        [
            ("the marker", AuthoredPresence.TOLERANT, None, None, PipeRunMode.LIVE, True),
            ("asked for one", AuthoredPresence.TOLERANT, None, 1, PipeRunMode.LIVE, True),
            ("asked for a single one", AuthoredPresence.TOLERANT, None, False, PipeRunMode.LIVE, True),
            ("asked for several", AuthoredPresence.TOLERANT, None, 3, PipeRunMode.LIVE, False),
            ("asked for any number", AuthoredPresence.TOLERANT, None, True, PipeRunMode.LIVE, False),
            ("a dry run", AuthoredPresence.TOLERANT, None, None, PipeRunMode.DRY, False),
            ("an optional output", AuthoredPresence.OPTIONAL, None, None, PipeRunMode.LIVE, False),
            ("a plain output", AuthoredPresence.PLAIN, None, None, PipeRunMode.LIVE, False),
        ],
    )
    def test_which_runs_tolerate(
        self,
        topic: str,
        presence: AuthoredPresence,
        multiplicity: VariableMultiplicity | None,
        asked: VariableMultiplicity | None,
        run_mode: PipeRunMode,
        expected: bool,
    ):
        output = StuffSpec(concept=ConceptFactory.make_native_concept(NativeConceptCode.TEXT), multiplicity=multiplicity, presence=presence)
        params = PipeRunParamsFactory.make_run_params(pipe_run_mode=run_mode).model_copy(update={"output_multiplicity": asked})
        assert declares_tolerance(output=output, pipe_run_params=params) == expected, topic
