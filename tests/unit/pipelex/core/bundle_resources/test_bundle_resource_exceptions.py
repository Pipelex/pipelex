import pytest
from mthds.protocol.problem.registry import CoreCode, ProblemDomain, RetryVerdict

from pipelex.base_exceptions import PipelexError
from pipelex.core.bundle_resources.exceptions import BundleResourceNotNamedError, BundleResourcePathError
from pipelex.errors.error_codes import ErrorCode
from pipelex.errors.problem import ProblemView


class TestBundleResourceExceptions:
    @pytest.mark.builds_problems_without_required_params(reason="builds each refusal with a message alone, to check its retry verdict")
    @pytest.mark.parametrize(
        ("error_class", "expected_code"),
        [
            (BundleResourceNotNamedError, CoreCode.REQUEST_INVALID),
            (BundleResourcePathError, CoreCode.SECURITY_INPUT_PATH_REFUSED),
        ],
    )
    def test_a_refusal_of_the_files_sent_says_running_it_again_cannot_succeed(
        self, error_class: type[PipelexError], expected_code: ErrorCode
    ) -> None:
        """Deterministic refusals of what the caller sent, so their problem documents carry `retry: no` in either view."""
        error = error_class("The files sent are refused.")

        for view in (ProblemView.CALLER, ProblemView.OPERATOR):
            problem = error.to_problem(view=view)
            assert problem.code == expected_code
            assert problem.domain == ProblemDomain.INPUT
            assert problem.retry == RetryVerdict.NO
            assert problem.to_wire()["retry"] == "no"
