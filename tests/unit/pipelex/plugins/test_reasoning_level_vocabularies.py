"""An LLM backend whose worker reads `reasoning_levels` registers the levels it sends, and the boot refuses every other declaration.

A model's `reasoning_levels` is read only by the workers that clamp to it, so a declaration on a model whose SDK's
worker does not read it would be silently ignored, and one naming a level the worker's provider has no word for could
never be sent. Both are refused when the runtime boots, naming the model, its backend and its SDK.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest

from pipelex.base_exceptions import PipelexSetupError
from pipelex.cogt.exceptions import InferenceBackendLibraryError
from pipelex.cogt.llm.reasoning_config_base import REASONING_LEVEL_SCALE
from pipelex.cogt.llm.thinking_mode import ThinkingMode
from pipelex.cogt.model_backends.constraints import ValuedConstraint
from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
from pipelex.cogt.model_backends.model_type import ModelType
from pipelex.cogt.usage.cost_category import CostCategory
from pipelex.interpreter_plugins.builtins import BUILTIN_PLUGINS
from pipelex.plugins.exceptions import InferenceBackendRegistrationError
from pipelex.plugins.inference_backend_registry import InferenceBackendRegistry, InferenceFamily, ReasoningLevelVocabulary
from pipelex.plugins.registrar import PluginRegistrar
from pipelex.providers.google.google_config import GoogleThinkingLevel
from pipelex.providers.mistral.mistral_config import MistralReasoningLevel
from pipelex.providers.openai.openai_config import OpenAIReasoningLevel
from pipelex.runtime_boot import RuntimeBoot

if TYPE_CHECKING:
    from pytest_mock import MockerFixture

    from pipelex.system.configuration.configs import PipelexConfig

_OPENAI = ReasoningLevelVocabulary(levels=frozenset(level.value for level in OpenAIReasoningLevel), thinking_mode=ThinkingMode.MANUAL)
_MISTRAL = ReasoningLevelVocabulary(levels=frozenset(level.value for level in MistralReasoningLevel), thinking_mode=ThinkingMode.MANUAL)
_GOOGLE = ReasoningLevelVocabulary(levels=frozenset(level.value for level in GoogleThinkingLevel), thinking_mode=ThinkingMode.ADAPTIVE)


def _build_registry() -> InferenceBackendRegistry:
    registrar = PluginRegistrar(config=cast("PipelexConfig", SimpleNamespace()))
    for plugin in BUILTIN_PLUGINS:
        plugin.register(registrar)
    return InferenceBackendRegistry(
        registrar.inference_backends,
        llm_request_checks=registrar.llm_request_checks,
        llm_reasoning_levels=registrar.llm_reasoning_levels,
    )


def _make_spec(
    *, sdk: str, reasoning_levels: list[str] | None, model_type: ModelType = ModelType.LLM, thinking_mode: ThinkingMode | None = None
) -> InferenceModelSpec:
    valued_constraints: dict[ValuedConstraint, Any] = {}
    if reasoning_levels is not None:
        valued_constraints[ValuedConstraint.REASONING_LEVELS] = reasoning_levels
    return InferenceModelSpec(
        backend_name="some_backend",
        name="some-model",
        sdk=sdk,
        model_type=model_type,
        model_id="some-model-id",
        outputs=["text"] if model_type == ModelType.LLM else ["image"],
        costs={CostCategory.INPUT: 1.0, CostCategory.OUTPUT: 1.0},
        thinking_mode=thinking_mode or (ThinkingMode.ADAPTIVE if model_type == ModelType.LLM else ThinkingMode.NONE),
        max_tokens=None,
        max_prompt_images=None,
        valued_constraints=valued_constraints,
    )


class TestReasoningLevelVocabularies:
    @pytest.mark.parametrize(
        ("sdk", "expected_vocabulary"),
        [
            ("openai", _OPENAI),
            ("azure_openai", _OPENAI),
            ("openai_responses", _OPENAI),
            ("azure_openai_responses", _OPENAI),
            ("google", _GOOGLE),
            ("anthropic", None),
            ("bedrock_anthropic", None),
            ("mistral", _MISTRAL),
            ("bedrock_boto3", None),
            ("bedrock_aioboto", None),
        ],
    )
    def test_each_built_in_llm_backend_registers_the_levels_its_worker_sends(
        self, sdk: str, expected_vocabulary: ReasoningLevelVocabulary | None
    ) -> None:
        assert _build_registry().lookup_llm_reasoning_levels(sdk=sdk) == expected_vocabulary

    def test_every_registered_level_is_on_the_reasoning_scale(self) -> None:
        registrar = PluginRegistrar(config=cast("PipelexConfig", SimpleNamespace()))
        for plugin in BUILTIN_PLUGINS:
            plugin.register(registrar)
        assert registrar.llm_reasoning_levels
        for vocabulary in registrar.llm_reasoning_levels.values():
            assert vocabulary.levels <= set(REASONING_LEVEL_SCALE)

    @pytest.mark.parametrize(
        ("sdk", "reasoning_levels", "thinking_mode"),
        [
            ("google", ["low", "medium", "high"], ThinkingMode.ADAPTIVE),
            ("google", ["low", "high", "xhigh"], ThinkingMode.ADAPTIVE),
            ("openai_responses", ["low", "medium", "high", "xhigh", "max"], ThinkingMode.MANUAL),
            ("openai", ["none", "low"], ThinkingMode.MANUAL),
            ("mistral", ["low", "high", "max"], ThinkingMode.MANUAL),
            ("anthropic", None, ThinkingMode.ADAPTIVE),
            ("google", None, ThinkingMode.MANUAL),
            # An SDK no plugin registered: its backend's plugin is not installed, which the run reports
            ("some_uninstalled_sdk", ["low", "high"], ThinkingMode.ADAPTIVE),
        ],
    )
    def test_a_declaration_the_worker_reads_boots(self, sdk: str, reasoning_levels: list[str] | None, thinking_mode: ThinkingMode) -> None:
        spec = _make_spec(sdk=sdk, reasoning_levels=reasoning_levels, thinking_mode=thinking_mode)
        _build_registry().refuse_unread_reasoning_levels(model_specs=[spec])

    @pytest.mark.parametrize("sdk", ["anthropic", "bedrock_anthropic", "bedrock_aioboto"])
    def test_a_declaration_on_an_sdk_whose_worker_does_not_read_it_is_refused(self, sdk: str) -> None:
        with pytest.raises(InferenceBackendLibraryError) as exc_info:
            _build_registry().refuse_unread_reasoning_levels(model_specs=[_make_spec(sdk=sdk, reasoning_levels=["low", "high"])])
        assert str(exc_info.value) == (
            f"Model 'some-model' of backend 'some_backend' declares reasoning_levels ['low', 'high'], which the worker of its sdk "
            f"'{sdk}' does not read, so the declaration would be ignored: remove it from the model's entry in the backend file"
        )
        assert exc_info.value.backend_name == "some_backend"

    @pytest.mark.parametrize(
        ("sdk", "thinking_mode", "read_mode"),
        [
            ("google", ThinkingMode.MANUAL, "adaptive"),
            ("google", ThinkingMode.NONE, "adaptive"),
            ("openai_responses", ThinkingMode.ADAPTIVE, "manual"),
            ("openai", ThinkingMode.NONE, "manual"),
            ("mistral", ThinkingMode.NONE, "manual"),
        ],
    )
    def test_a_declaration_on_a_model_in_a_mode_its_worker_does_not_read_it_in_is_refused(
        self, sdk: str, thinking_mode: ThinkingMode, read_mode: str
    ) -> None:
        spec = _make_spec(sdk=sdk, reasoning_levels=["low", "high"], thinking_mode=thinking_mode)
        with pytest.raises(InferenceBackendLibraryError) as exc_info:
            _build_registry().refuse_unread_reasoning_levels(model_specs=[spec])
        assert str(exc_info.value) == (
            f"Model 'some-model' of backend 'some_backend' declares reasoning_levels ['low', 'high'], which the worker of its sdk "
            f"'{sdk}' reads only for a model with thinking_mode={read_mode}, and this one has thinking_mode={thinking_mode}, so the "
            "declaration would be ignored: remove it from the model's entry in the backend file"
        )

    def test_a_declaration_on_a_model_that_is_not_an_llm_is_refused(self) -> None:
        spec = _make_spec(sdk="google", reasoning_levels=["low"], model_type=ModelType.IMG_GEN)
        with pytest.raises(InferenceBackendLibraryError, match=r"declares reasoning_levels \['low'\], which the worker of its sdk 'google'"):
            _build_registry().refuse_unread_reasoning_levels(model_specs=[spec])

    def test_a_level_the_provider_has_no_word_for_is_refused(self) -> None:
        with pytest.raises(InferenceBackendLibraryError) as exc_info:
            _build_registry().refuse_unread_reasoning_levels(model_specs=[_make_spec(sdk="google", reasoning_levels=["low", "high", "max"])])
        assert str(exc_info.value) == (
            "Model 'some-model' of backend 'some_backend' declares reasoning_levels ['low', 'high', 'max'], which names ['max'], "
            "a level the worker of its sdk 'google' has no word for: its levels are ['minimal', 'low', 'medium', 'high', 'xhigh']"
        )

    @pytest.mark.parametrize("llm_only_kwarg", ["reasoning_levels", "check_llm_request"])
    def test_an_llm_setting_given_to_another_family_is_refused(self, mocker: MockerFixture, llm_only_kwarg: str) -> None:
        """Another family's backend has no use for it, so it would be dropped without a word."""
        registrar = PluginRegistrar(config=cast("PipelexConfig", SimpleNamespace()))
        llm_only_value: Any = (
            ReasoningLevelVocabulary(levels=frozenset({"low"}), thinking_mode=ThinkingMode.ADAPTIVE)
            if llm_only_kwarg == "reasoning_levels"
            else mocker.MagicMock()
        )
        with pytest.raises(InferenceBackendRegistrationError, match=f"passes `{llm_only_kwarg}`, which only an LLM backend takes"):
            registrar.add_inference_backend(
                family=InferenceFamily.IMG_GEN, sdk="some_img_gen", make_worker=mocker.MagicMock(), **{llm_only_kwarg: llm_only_value}
            )
        assert (InferenceFamily.IMG_GEN, "some_img_gen") not in registrar.inference_backends

    def test_the_levels_outlive_a_family_swap(self, mocker: MockerFixture) -> None:
        registrar = PluginRegistrar(config=cast("PipelexConfig", SimpleNamespace()))
        vocabulary = ReasoningLevelVocabulary(levels=frozenset({"low", "high"}), thinking_mode=ThinkingMode.ADAPTIVE)
        registrar.add_inference_backend(family=InferenceFamily.LLM, sdk="some_llm", make_worker=mocker.MagicMock(), reasoning_levels=vocabulary)
        assert registrar.llm_reasoning_levels == {"some_llm": vocabulary}
        registry = InferenceBackendRegistry(registrar.inference_backends, llm_reasoning_levels=registrar.llm_reasoning_levels)
        swapped = registry.with_family(family=InferenceFamily.LLM, backends={})
        assert swapped.lookup_llm_reasoning_levels(sdk="some_llm") == vocabulary

    def test_the_boot_reports_the_refusal_as_the_backend_library_s(self) -> None:
        spec = _make_spec(sdk="anthropic", reasoning_levels=["low", "high"])
        with pytest.raises(PipelexSetupError) as exc_info:
            RuntimeBoot.refuse_unread_reasoning_levels(registry=_build_registry(), model_specs=[spec])
        message = str(exc_info.value)
        assert "inference backend library" in message
        assert "Model 'some-model' of backend 'some_backend' declares reasoning_levels ['low', 'high']" in message
        assert isinstance(exc_info.value.__cause__, InferenceBackendLibraryError)

    def test_the_boot_passes_a_declaration_the_worker_reads(self) -> None:
        spec = _make_spec(sdk="google", reasoning_levels=["low"], thinking_mode=ThinkingMode.ADAPTIVE)
        RuntimeBoot.refuse_unread_reasoning_levels(registry=_build_registry(), model_specs=[spec])
