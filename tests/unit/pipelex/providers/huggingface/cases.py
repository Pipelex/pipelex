"""Test data for HuggingFace worker error handling tests."""

from typing import ClassVar

from pipelex.cogt.exceptions import InferenceErrorCategory
from pipelex.cogt.inference.error_classification import UserActionKind


class HuggingFaceErrorHandlingCases:
    """Test cases for HuggingFace ImgGen worker SDK exception handling.

    Each tuple: (topic, status_code_or_none, message, expected_category, expected_user_action_kind)
    """

    HF_HTTP_ERROR_CASES: ClassVar[list[tuple[str, int | None, str, InferenceErrorCategory, UserActionKind]]] = [
        (
            "rate_limit_429",
            429,
            "Rate limit exceeded",
            InferenceErrorCategory.TRANSIENT,
            UserActionKind.WAIT_AND_RETRY,
        ),
        (
            "quota_exhausted_402",
            402,
            "Quota exhausted",
            InferenceErrorCategory.CAPACITY,
            UserActionKind.CHECK_BILLING,
        ),
        (
            "auth_error_401",
            401,
            "Invalid token",
            InferenceErrorCategory.CONFIGURATION,
            UserActionKind.CHECK_CREDENTIALS,
        ),
        (
            "forbidden_403",
            403,
            "Access denied",
            InferenceErrorCategory.CONFIGURATION,
            UserActionKind.CHECK_CREDENTIALS,
        ),
        (
            "bad_request_400",
            400,
            "Invalid parameters",
            InferenceErrorCategory.UNKNOWN,
            UserActionKind.CONTACT_SUPPORT,
        ),
        (
            # An HfHubHTTPError without an HTTP status is statusless from the classifier's
            # point of view; the unified classifier maps it to UNKNOWN/CONTACT_SUPPORT.
            "unknown_status_none",
            None,
            "Unknown error occurred",
            InferenceErrorCategory.UNKNOWN,
            UserActionKind.CONTACT_SUPPORT,
        ),
        (
            # A 4xx with no arm of its own is a client error that no retry clears, not TRANSIENT.
            "unhandled_conflict_409",
            409,
            "Conflict",
            InferenceErrorCategory.CONFIGURATION,
            UserActionKind.CHANGE_INPUT,
        ),
        (
            "unhandled_unprocessable_422",
            422,
            "Unprocessable entity",
            InferenceErrorCategory.CONFIGURATION,
            UserActionKind.CHANGE_INPUT,
        ),
        (
            # An image generation is billed and not idempotent, so a failure after it was sent is an unknown outcome.
            "server_error_503",
            503,
            "Service unavailable",
            InferenceErrorCategory.AMBIGUOUS,
            UserActionKind.WAIT_AND_RETRY,
        ),
        (
            "server_error_500",
            500,
            "Internal server error",
            InferenceErrorCategory.AMBIGUOUS,
            UserActionKind.WAIT_AND_RETRY,
        ),
    ]

    TIMEOUT_CASES: ClassVar[list[tuple[str, InferenceErrorCategory, UserActionKind]]] = [
        (
            "inference_timeout",
            InferenceErrorCategory.AMBIGUOUS,
            UserActionKind.WAIT_AND_RETRY,
        ),
    ]
