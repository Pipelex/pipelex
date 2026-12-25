"""Test data for Linkup worker error handling tests."""

from typing import ClassVar

from linkup import (
    LinkupAuthenticationError,
    LinkupInsufficientCreditError,
    LinkupInvalidRequestError,
    LinkupNoResultError,
    LinkupTimeoutError,
    LinkupTooManyRequestsError,
    LinkupUnknownError,
)

from pipelex.cogt.exceptions import InferenceErrorCategory
from pipelex.cogt.inference.error_classification import UserActionKind


class LinkupSearchErrorHandlingCases:
    """Test cases for Linkup search worker exception handling.

    Each tuple: (topic, exception_class, exception_message, expected_category, expected_user_action_kind)
    """

    SEARCH_ERROR_CASES: ClassVar[list[tuple[str, type[Exception], str, InferenceErrorCategory, UserActionKind]]] = [
        (
            "auth_error",
            LinkupAuthenticationError,
            "Invalid API key",
            InferenceErrorCategory.CONFIGURATION,
            UserActionKind.CHECK_CREDENTIALS,
        ),
        (
            "insufficient_credit",
            LinkupInsufficientCreditError,
            "No credits remaining",
            InferenceErrorCategory.CAPACITY,
            UserActionKind.CHECK_BILLING,
        ),
        (
            "rate_limit",
            LinkupTooManyRequestsError,
            "Too many requests",
            InferenceErrorCategory.TRANSIENT,
            UserActionKind.WAIT_AND_RETRY,
        ),
        (
            "timeout",
            LinkupTimeoutError,
            "Request timed out",
            InferenceErrorCategory.TRANSIENT,
            UserActionKind.WAIT_AND_RETRY,
        ),
        (
            "invalid_request",
            LinkupInvalidRequestError,
            "Bad query format",
            InferenceErrorCategory.UNKNOWN,
            UserActionKind.CONTACT_SUPPORT,
        ),
        (
            "no_result",
            LinkupNoResultError,
            "No results found",
            InferenceErrorCategory.CONTENT,
            UserActionKind.CHANGE_INPUT,
        ),
        (
            "unknown_error",
            LinkupUnknownError,
            "Something went wrong",
            InferenceErrorCategory.TRANSIENT,
            UserActionKind.WAIT_AND_RETRY,
        ),
    ]
