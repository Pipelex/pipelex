"""Unit tests for the main CLI error handlers."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
import typer

from pipelex.cli.error_handlers import (
    ErrorContext,
    handle_model_choice_error,
)
from pipelex.cogt.model_backends.model_type import ModelType
from pipelex.core.pipes.exceptions import PipeOperatorModelChoiceError

if TYPE_CHECKING:
    from pytest_mock import MockerFixture


class TestErrorHandlers:
    """Tests for Rich error handler functions."""

    def test_handle_model_choice_error_exits_and_reads_the_advice(self, mocker: MockerFixture) -> None:
        """handle_model_choice_error should read the advice for its tip and exit with code 1."""
        mocker.patch("pipelex.cli.error_handlers.get_error_console")
        exc = PipeOperatorModelChoiceError(
            message="model 'gpt-5' not found",
            pipe_type="llm_text",
            pipe_code="my_pipe",
            domain_code="my_domain",
            field_name="model",
            model_type=ModelType.LLM,
            model_choice="gpt-5",
        )
        spy = mocker.spy(exc, "advised_action")

        with pytest.raises(typer.Exit) as exc_info:
            handle_model_choice_error(exc, context=ErrorContext.PIPE_RUN)

        assert exc_info.value.exit_code == 1
        spy.assert_called_once()
