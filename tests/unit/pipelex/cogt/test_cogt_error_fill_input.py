from mthds.protocol.problem.registry import CoreCode

from pipelex.cogt.exceptions import ExtractJobFailureError, TranscriptionJobFailureError
from pipelex.errors.problem import ProblemView
from pipelex.tools.uri.exceptions import UriContentTooLargeError


class TestCogtErrorFillInput:
    def test_an_input_code_with_no_input_is_given_the_step_s(self):
        """A refusal of the step's file, classified with an input code, names the input its worker knows, and its sentence renders."""
        error = TranscriptionJobFailureError("The gateway refused the recording's address.").with_error_code(CoreCode.INPUT_REFERENCE_NOT_FOUND)

        error.fill_input(input_name="recording")

        assert error.caller_params()["input"] == "recording"
        problem = error.to_problem(view=ProblemView.CALLER)
        assert problem.detail is not None
        assert "'recording'" in problem.detail

    def test_a_code_that_names_no_input_is_left_as_it_is(self):
        """A failure whose code's sentences name no input is given none, which would be dropped and logged."""
        error = TranscriptionJobFailureError("The provider failed.").with_error_code(CoreCode.PROVIDER_FAILED)

        error.fill_input(input_name="recording")

        assert error.given_params == {}

    def test_an_input_named_along_the_chain_is_kept(self):
        """An input some error already named, by its own facts or by its raise site, is never replaced."""
        given = ExtractJobFailureError("The document is unreadable.").with_error_code(CoreCode.INPUT_FILE_UNREADABLE).with_params(input="invoice")
        given.fill_input(input_name="document")
        assert given.caller_params()["input"] == "invoice"

        cause = UriContentTooLargeError("Too large.", input_name="attachments[2]", limit=10, size=20)
        wrapper = ExtractJobFailureError("The document is too large.")
        wrapper.__cause__ = cause
        wrapper.fill_input(input_name="document")
        assert wrapper.resolve_error_code() == CoreCode.INPUT_TOO_LARGE
        assert wrapper.caller_params()["input"] == "attachments[2]"

    def test_no_input_name_changes_nothing(self):
        """A step whose input is unknown leaves the failure as it is."""
        error = TranscriptionJobFailureError("The gateway refused the recording's address.").with_error_code(CoreCode.INPUT_REFERENCE_NOT_FOUND)

        error.fill_input(input_name=None)

        assert error.given_params == {}
