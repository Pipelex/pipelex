from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from mthds.protocol.problem.registry import CoreCode
from typing_extensions import override

from pipelex.cogt.exceptions import LLMCapabilityError, LLMSettingRefusedError
from pipelex.cogt.llm.llm_job_components import ReasoningEffort
from pipelex.cogt.llm.llm_setting import LLMModelChoice, LLMSetting
from pipelex.cogt.models.model_reference import ModelReference
from pipelex.core.pipes.exceptions import PipeValidationError
from pipelex.errors.error_codes import error_code_spec
from pipelex.errors.problem import ProblemView
from pipelex.pipe_operators.shared.llm_setting_check import refuse_llm_setting_its_model_refuses
from pipelex.validation_error_types import PipeValidationErrorType

if TYPE_CHECKING:
    from pytest_mock import MockerFixture

_SETTING = LLMSetting(model="@some-alias", temperature=0.2, reasoning_effort=ReasoningEffort.HIGH)
_WORKER_REFUSAL = "Model 'some-model' does not support reasoning (thinking_mode=none)"


class _ClassNamedCapabilityError(LLMCapabilityError):
    """A refusal whose class, not its raise site, names the capability the model lacks, as a plugin's may."""

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"model": "some-model", "capability": "reasoning"}


class TestLLMSettingCheck:
    @classmethod
    def _patch_deck_overrides(cls, mocker: MockerFixture, *, for_text: LLMModelChoice | None, for_object: LLMModelChoice | None) -> None:
        deck = SimpleNamespace(llm_choice_overrides=SimpleNamespace(for_text=for_text, for_object=for_object))
        mocker.patch("pipelex.pipe_operators.shared.llm_setting_check.get_model_deck", return_value=deck)

    @pytest.mark.parametrize(
        ("llm_choice", "field_name", "is_structured", "expected_message", "expected_model_reference"),
        [
            pytest.param(
                ModelReference.parse("$deep-analysis"),
                "model",
                True,
                "PipeLLM 'answer_it' generates a structured output with the model setting `$deep-analysis` its `model` names, "
                f"which the model it resolves to refuses: {_WORKER_REFUSAL}. Name another setting in `model`, or one whose model takes it.",
                "$deep-analysis",
                id="preset_reference",
            ),
            pytest.param(
                _SETTING,
                "model_to_structure",
                True,
                "PipeLLM 'answer_it' generates a structured output with the model setting its `model_to_structure` writes inline, "
                f"which the model it resolves to refuses: {_WORKER_REFUSAL}. "
                "Change the setting in `model_to_structure`, or name a model that takes it.",
                None,
                id="inline_setting",
            ),
            pytest.param(
                None,
                None,
                False,
                "PipeLLM 'answer_it' generates text with the model deck's default setting for text, "
                f"which the model it resolves to refuses: {_WORKER_REFUSAL}. "
                "Name a model setting in the pipe, or change `for_text` in the deck's `[llm.choice_defaults]`.",
                None,
                id="deck_default_for_text",
            ),
            pytest.param(
                None,
                None,
                True,
                "PipeLLM 'answer_it' generates a structured output with the model deck's default setting for structured outputs, "
                f"which the model it resolves to refuses: {_WORKER_REFUSAL}. "
                "Name a model setting in the pipe, or change `for_object` in the deck's `[llm.choice_defaults]`.",
                None,
                id="deck_default_for_structured_outputs",
            ),
        ],
    )
    def test_a_refusal_names_the_pipe_the_setting_and_the_model_s_reason(
        self,
        mocker: MockerFixture,
        llm_choice: LLMModelChoice | None,
        field_name: str | None,
        is_structured: bool,
        expected_message: str,
        expected_model_reference: str | None,
    ) -> None:
        self._patch_deck_overrides(mocker, for_text=None, for_object=None)
        check = mocker.patch(
            "pipelex.pipe_operators.shared.llm_setting_check.check_llm_setting_with_served_model",
            side_effect=LLMSettingRefusedError(_WORKER_REFUSAL),
        )
        with pytest.raises(PipeValidationError) as exc_info:
            refuse_llm_setting_its_model_refuses(
                pipe_type="PipeLLM",
                pipe_code="answer_it",
                domain_code="some_domain",
                llm_setting=_SETTING,
                llm_choice=llm_choice,
                field_name=field_name,
                is_structured=is_structured,
            )
        check.assert_called_once_with(llm_setting=_SETTING, is_structured=is_structured)
        refusal = exc_info.value
        assert str(refusal) == expected_message
        assert refusal.error_type == PipeValidationErrorType.LLM_SETTING_REFUSED_BY_MODEL
        assert refusal.pipe_code == "answer_it"
        assert refusal.domain_code == "some_domain"
        assert refusal.field_name == field_name
        assert refusal.model_reference == expected_model_reference

    def test_a_model_its_backend_misdeclares_is_located_on_the_step_that_uses_it(self, mocker: MockerFixture) -> None:
        """A `reasoning_levels` word the provider has no level for is a backend file's fault, reported where a step meets it."""
        self._patch_deck_overrides(mocker, for_text=None, for_object=None)
        misdeclared = (
            "Model 'some-model' declares reasoning_levels ['max'], which this provider has no level for: its levels are ['low']. "
            "Correct `reasoning_levels` in the model's backend file"
        )
        mocker.patch(
            "pipelex.pipe_operators.shared.llm_setting_check.check_llm_setting_with_served_model",
            side_effect=LLMSettingRefusedError(misdeclared).with_params(model="some-model", capability="reasoning_levels"),
        )
        with pytest.raises(PipeValidationError) as exc_info:
            refuse_llm_setting_its_model_refuses(
                pipe_type="PipeLLM",
                pipe_code="answer_it",
                domain_code="some_domain",
                llm_setting=_SETTING,
                llm_choice=ModelReference.parse("$deep-analysis"),
                field_name="model",
                is_structured=False,
            )
        refusal = exc_info.value
        assert str(refusal).startswith(
            "PipeLLM 'answer_it' generates text with the model setting `$deep-analysis` its `model` names, which the model it resolves to "
            f"refuses: {misdeclared}. "
        )
        assert refusal.pipe_code == "answer_it"
        assert refusal.field_name == "model"
        assert refusal.caller_params()["capability"] == "reasoning_levels"

    def test_a_setting_the_model_takes_passes(self, mocker: MockerFixture) -> None:
        mocker.patch("pipelex.pipe_operators.shared.llm_setting_check.check_llm_setting_with_served_model", return_value=None)
        refuse_llm_setting_its_model_refuses(
            pipe_type="PipeStructure",
            pipe_code="structure_it",
            domain_code="some_domain",
            llm_setting=_SETTING,
            llm_choice=_SETTING,
            field_name="model",
            is_structured=True,
        )

    @pytest.mark.parametrize(
        ("is_structured", "expected_setting", "expected_remedy"),
        [
            pytest.param(
                False,
                "the model deck's override for text",
                "change `for_text` in the deck's `[llm.choice_overrides]`.",
                id="text",
            ),
            pytest.param(
                True,
                "the model deck's override for structured outputs",
                "change `for_object` in the deck's `[llm.choice_overrides]`.",
                id="structured_output",
            ),
        ],
    )
    def test_a_deck_override_is_named_as_the_source_of_the_setting(
        self, mocker: MockerFixture, is_structured: bool, expected_setting: str, expected_remedy: str
    ) -> None:
        """The deck's chain reads its override before its default, so changing the default would not move the setting."""
        self._patch_deck_overrides(mocker, for_text=_SETTING, for_object=_SETTING)
        mocker.patch(
            "pipelex.pipe_operators.shared.llm_setting_check.check_llm_setting_with_served_model",
            side_effect=LLMSettingRefusedError(_WORKER_REFUSAL),
        )
        with pytest.raises(PipeValidationError) as exc_info:
            refuse_llm_setting_its_model_refuses(
                pipe_type="PipeLLM",
                pipe_code="answer_it",
                domain_code="some_domain",
                llm_setting=_SETTING,
                llm_choice=None,
                field_name=None,
                is_structured=is_structured,
            )
        message = str(exc_info.value)
        assert expected_setting in message
        assert message.endswith(expected_remedy)
        assert "choice_defaults" not in message

    @pytest.mark.builds_problems_without_required_params(
        reason="a worker's own refusal, built with a message alone, is named by its code's title, which is what the test checks"
    )
    def test_a_refusal_not_worded_for_the_caller_is_named_by_its_title(self, mocker: MockerFixture) -> None:
        """A worker's own refusal names the SDK and the backend, which a verdict kept under strict disclosure must not show."""
        self._patch_deck_overrides(mocker, for_text=None, for_object=None)
        mocker.patch(
            "pipelex.pipe_operators.shared.llm_setting_check.check_llm_setting_with_served_model",
            side_effect=LLMCapabilityError("Model 'some-model → SDK[internal]•Backend[internal]' refuses"),
        )
        with pytest.raises(PipeValidationError) as exc_info:
            refuse_llm_setting_its_model_refuses(
                pipe_type="PipeLLM",
                pipe_code="answer_it",
                domain_code="some_domain",
                llm_setting=_SETTING,
                llm_choice=_SETTING,
                field_name="model",
                is_structured=False,
            )
        message = str(exc_info.value)
        assert "internal" not in message
        capability_title = error_code_spec(CoreCode.MODEL_CAPABILITY_UNSUPPORTED).title.rstrip(".")
        assert f"which the model it resolves to refuses: {capability_title}. " in message

    def test_the_capability_a_refusal_s_class_names_reaches_the_verdict(self, mocker: MockerFixture) -> None:
        """The capability is read from both channels a refusal gives it by, its class's facts as well as its raise site's."""
        self._patch_deck_overrides(mocker, for_text=None, for_object=None)
        mocker.patch(
            "pipelex.pipe_operators.shared.llm_setting_check.check_llm_setting_with_served_model",
            side_effect=_ClassNamedCapabilityError("Model 'some-model' does not reason"),
        )
        with pytest.raises(PipeValidationError) as exc_info:
            refuse_llm_setting_its_model_refuses(
                pipe_type="PipeLLM",
                pipe_code="answer_it",
                domain_code="some_domain",
                llm_setting=_SETTING,
                llm_choice=_SETTING,
                field_name="model",
                is_structured=False,
            )

        params = exc_info.value.to_problem(view=ProblemView.CALLER).params
        assert params is not None
        assert params.as_wire().get("capability") == "reasoning"
