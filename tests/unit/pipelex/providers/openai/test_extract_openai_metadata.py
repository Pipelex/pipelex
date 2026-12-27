"""Tests for ``extract_openai_metadata``.

The helper distills an OpenAI SDK exception into a ``ProviderErrorMetadata``
payload. It must tolerate the SDK's two exception shapes:

- ``APIStatusError`` subclasses (e.g. ``RateLimitError``, ``BadRequestError``)
  carry ``status_code``, ``request_id`` (from ``x-request-id`` header),
  ``response.headers``, and ``body`` (already pre-unwrapped by the SDK so
  ``body["type"]`` / ``body["code"]`` sit at the top level).
- ``APIConnectionError`` / ``APITimeoutError`` only carry ``request`` and a
  ``message``; every status-related field must come back as ``None``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import httpx
import openai
import pytest

from pipelex.cogt.inference.error_classification import extract_openai_metadata

_REQUEST = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")


def _make_response(status_code: int, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(status_code=status_code, request=_REQUEST, headers=headers or {})


class TestExtractOpenAIMetadata:
    """``extract_openai_metadata`` produces a populated payload for every SDK exception shape we care about."""

    @pytest.mark.parametrize(
        ("exc", "expected_type", "expected_status_code", "expected_request_id", "expected_code"),
        [
            pytest.param(
                openai.RateLimitError(
                    "rate limited",
                    response=_make_response(429, headers={"x-request-id": "req_abc123"}),
                    body={"type": "rate_limit_error", "code": "rate_limit_exceeded", "message": "too many requests"},
                ),
                "RateLimitError",
                429,
                "req_abc123",
                "rate_limit_error",
                id="rate_limit",
            ),
            pytest.param(
                openai.AuthenticationError(
                    "Invalid API key",
                    response=_make_response(401, headers={"x-request-id": "req_auth_xyz"}),
                    body={"type": "invalid_request_error", "code": "invalid_api_key"},
                ),
                "AuthenticationError",
                401,
                "req_auth_xyz",
                "invalid_request_error",
                id="authentication",
            ),
            pytest.param(
                openai.NotFoundError(
                    "Model not found",
                    response=_make_response(404),
                    body={"type": "invalid_request_error", "code": "model_not_found"},
                ),
                "NotFoundError",
                404,
                None,
                "invalid_request_error",
                id="not_found",
            ),
        ],
    )
    def test_extracts_the_fields_of_a_status_error(
        self,
        exc: openai.APIStatusError,
        expected_type: str,
        expected_status_code: int,
        expected_request_id: str | None,
        expected_code: str,
    ) -> None:
        metadata = extract_openai_metadata(exc)

        assert metadata.provider == "openai"
        assert metadata.sdk_exception_type == expected_type
        assert metadata.status_code == expected_status_code
        assert metadata.request_id == expected_request_id
        assert metadata.provider_error_code == expected_code

    def test_extracts_retry_after_seconds_when_header_present(self) -> None:
        exc = openai.RateLimitError(
            "rate limited",
            response=_make_response(429, headers={"retry-after": "5"}),
            body=None,
        )

        metadata = extract_openai_metadata(exc)

        assert metadata.retry_after_seconds == 5.0

    @pytest.mark.parametrize(
        "headers",
        [
            pytest.param({}, id="no_header"),
            pytest.param({"retry-after": "not-a-date"}, id="neither_a_number_nor_a_date"),
        ],
    )
    def test_retry_after_seconds_is_none_without_a_readable_header(self, headers: dict[str, str]) -> None:
        exc = openai.RateLimitError(
            "rate limited",
            response=_make_response(429, headers=headers),
            body=None,
        )

        metadata = extract_openai_metadata(exc)

        assert metadata.retry_after_seconds is None

    def test_retry_after_seconds_parses_future_http_date(self) -> None:
        """``Retry-After`` may be an HTTP-date, not just a number of seconds."""
        future = format_datetime(datetime.now(UTC) + timedelta(hours=1), usegmt=True)
        exc = openai.RateLimitError(
            "rate limited",
            response=_make_response(429, headers={"retry-after": future}),
            body=None,
        )

        metadata = extract_openai_metadata(exc)

        assert metadata.retry_after_seconds is not None
        assert metadata.retry_after_seconds > 0.0

    def test_retry_after_seconds_clamps_past_http_date_to_zero(self) -> None:
        past = format_datetime(datetime.now(UTC) - timedelta(hours=1), usegmt=True)
        exc = openai.RateLimitError(
            "rate limited",
            response=_make_response(429, headers={"retry-after": past}),
            body=None,
        )

        metadata = extract_openai_metadata(exc)

        assert metadata.retry_after_seconds == 0.0

    def test_extracts_provider_error_code_from_type_attribute(self) -> None:
        """OpenAI SDK pre-unwraps ``body["error"]`` into ``exc.type`` / ``exc.code``."""
        exc = openai.BadRequestError(
            "bad input",
            response=_make_response(400),
            body={"type": "invalid_request_error", "code": "missing_field", "message": "missing field"},
        )

        metadata = extract_openai_metadata(exc)

        assert metadata.provider_error_code == "invalid_request_error"
        assert metadata.status_code == 400

    def test_falls_back_to_code_when_type_is_absent(self) -> None:
        exc = openai.BadRequestError(
            "bad input",
            response=_make_response(400),
            body={"code": "missing_field", "message": "missing field"},
        )

        metadata = extract_openai_metadata(exc)

        assert metadata.provider_error_code == "missing_field"

    @pytest.mark.parametrize(
        ("exc", "expected_type"),
        [
            pytest.param(openai.APIConnectionError(message="Connection refused", request=_REQUEST), "APIConnectionError", id="connection"),
            pytest.param(openai.APITimeoutError(request=_REQUEST), "APITimeoutError", id="timeout"),
        ],
    )
    def test_an_error_without_a_response_has_no_status_fields(self, exc: openai.APIConnectionError, expected_type: str) -> None:
        metadata = extract_openai_metadata(exc)

        assert metadata.provider == "openai"
        assert metadata.sdk_exception_type == expected_type
        assert metadata.status_code is None
        assert metadata.request_id is None
        assert metadata.retry_after_seconds is None
        assert metadata.provider_error_code is None

    def test_body_without_type_or_code_yields_none_provider_error_code(self) -> None:
        exc = openai.BadRequestError(
            "bad input",
            response=_make_response(400),
            body={"message": "no error code"},
        )

        metadata = extract_openai_metadata(exc)

        assert metadata.provider_error_code is None
