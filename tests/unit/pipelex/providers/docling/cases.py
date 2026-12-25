"""Test data for Docling worker error handling tests."""

from typing import ClassVar

from pipelex.cogt.exceptions import InferenceErrorCategory
from pipelex.cogt.inference.error_classification import UserActionKind


class DoclingErrorHandlingCases:
    """Test cases for Docling extract worker exception handling.

    Each tuple: (topic, exception_class, exception_message, expected_category, expected_user_action_kind)
    """

    EXTRACTION_ERROR_CASES: ClassVar[list[tuple[str, type[Exception], str, InferenceErrorCategory, UserActionKind]]] = [
        (
            "permission_error_subclass_of_os_error",
            PermissionError,
            "Permission denied: /tmp/restricted.pdf",
            InferenceErrorCategory.UNKNOWN,
            UserActionKind.CONTACT_SUPPORT,
        ),
        (
            "not_implemented_error_subclass_of_runtime_error",
            NotImplementedError,
            "Conversion path not implemented",
            InferenceErrorCategory.CONTENT,
            UserActionKind.CHANGE_INPUT,
        ),
    ]
