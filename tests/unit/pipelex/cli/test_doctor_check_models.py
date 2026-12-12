"""Unit tests for doctor's check_models — backend file and model deck validation paths.

All inference-adjacent collaborators (backend files probe, ModelManager) are mocked at the doctor module namespace: these tests cover the
decision tree, not the model loading itself.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from pipelex.cli.commands.doctor_cmd import BackendFileReport, check_models
from pipelex.cogt.exceptions import (
    InferenceBackendCredentialsError,
    InferenceBackendCredentialsErrorType,
    InferenceBackendLibraryError,
    InferenceBackendLibraryValidationError,
    ModelDeckValidationError,
    RoutingProfileLibraryError,
)
from pipelex.cogt.llm.thinking_mode import ThinkingMode
from pipelex.cogt.model_backends.constraints import ValuedConstraint
from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
from pipelex.cogt.model_backends.model_type import ModelType
from pipelex.cogt.usage.cost_category import CostCategory
from pipelex.tools.secrets.env_secrets_provider import EnvSecretsProvider

if TYPE_CHECKING:
    from pathlib import Path

    from pytest_mock import MockerFixture


# The provider the doctor's runtime setup built from ``[runtime.secrets]``: what the backends resolve their credentials through.
SECRETS_PROVIDER = EnvSecretsProvider()
VAULT_TOKEN = "hvs.models-row-token-0123456789"


class TestCheckModels:
    @pytest.fixture
    def healthy_backend_files(self, mocker: MockerFixture) -> None:
        mocker.patch(
            "pipelex.cli.commands.doctor_cmd.check_backend_files",
            return_value=(True, {}, "All backend files are valid"),
        )

    @pytest.fixture
    def models_manager(self, mocker: MockerFixture) -> Any:
        manager_mock = mocker.Mock()
        manager_mock.get_model_deck.return_value.inference_models.all_specs.return_value = []
        mocker.patch("pipelex.cli.commands.doctor_cmd.ModelManager", return_value=manager_mock)
        return manager_mock

    def test_backend_files_unhealthy_short_circuits(self, mocker: MockerFixture) -> None:
        """Invalid backend files stop the check before any model loading."""
        bad_report = BackendFileReport(
            backend_name="openai",
            file_path="/cfg/inference/backends/openai.toml",
            is_valid=False,
            error_message="openai: bad spec",
        )
        mocker.patch(
            "pipelex.cli.commands.doctor_cmd.check_backend_files",
            return_value=(False, {"openai": bad_report}, "1 backend file(s) have validation errors"),
        )
        manager_class_mock = mocker.patch("pipelex.cli.commands.doctor_cmd.ModelManager")

        healthy, message, reports = check_models(secrets_provider=SECRETS_PROVIDER)

        assert healthy is False
        assert message == "Backend configuration error: openai: bad spec"
        assert reports == {"openai": bad_report}
        manager_class_mock.assert_not_called()

    @pytest.mark.usefixtures("healthy_backend_files")
    def test_happy_path(self, models_manager: Any) -> None:
        """With valid backend files and a valid deck, models are healthy."""
        healthy, message, reports = check_models(secrets_provider=SECRETS_PROVIDER)

        assert healthy is True
        assert message == "Models are valid"
        assert reports == {}
        models_manager.setup.assert_called_once()
        models_manager.validate_model_deck.assert_called_once()

    @pytest.mark.usefixtures("healthy_backend_files")
    def test_a_reasoning_levels_declaration_the_boot_refuses_is_reported(self, models_manager: Any) -> None:
        """The boot refuses a declaration no worker would read, so the doctor must not call the models valid."""
        spec = InferenceModelSpec(
            backend_name="anthropic",
            name="some-claude",
            sdk="anthropic",
            model_type=ModelType.LLM,
            model_id="some-claude-id",
            outputs=["text"],
            costs={CostCategory.INPUT: 1.0, CostCategory.OUTPUT: 1.0},
            thinking_mode=ThinkingMode.ADAPTIVE,
            max_tokens=None,
            max_prompt_images=None,
            valued_constraints={ValuedConstraint.REASONING_LEVELS: ["low", "high"]},
        )
        models_manager.get_model_deck.return_value.inference_models.all_specs.return_value = [spec]

        healthy, message, _ = check_models(secrets_provider=SECRETS_PROVIDER)

        assert healthy is False
        assert "Model 'some-claude' of backend 'anthropic' declares reasoning_levels ['low', 'high']" in message

    @pytest.mark.usefixtures("healthy_backend_files")
    def test_model_deck_validation_error(self, models_manager: Any) -> None:
        """A deck validation failure is reported as a models error."""
        models_manager.validate_model_deck.side_effect = ModelDeckValidationError("preset broken")

        healthy, message, _ = check_models(secrets_provider=SECRETS_PROVIDER)

        assert healthy is False
        assert message == "Error checking models: preset broken"

    def test_backend_library_error_updates_declared_backend_report(self, mocker: MockerFixture, models_manager: Any) -> None:
        """A library error declaring a known backend flips that backend's report to invalid."""
        openai_report = BackendFileReport(
            backend_name="openai",
            file_path="/cfg/inference/backends/openai.toml",
            is_valid=True,
        )
        mocker.patch(
            "pipelex.cli.commands.doctor_cmd.check_backend_files",
            return_value=(True, {"openai": openai_report}, "All backend files are valid"),
        )
        models_manager.setup.side_effect = InferenceBackendLibraryError("cannot resolve model", backend_name="openai")

        healthy, message, reports = check_models(secrets_provider=SECRETS_PROVIDER)

        assert healthy is False
        assert message == "Error checking models: cannot resolve model"
        assert reports["openai"].is_valid is False
        assert reports["openai"].error_message == "cannot resolve model"

    def test_backend_library_error_spares_backend_named_only_in_prose(self, mocker: MockerFixture, models_manager: Any) -> None:
        """The loader's unknown-key advice can name another backend in prose, as a header such as `anthropic-beta`
        does. Only the backend the error declares records it — anthropic's file is untouched.
        """
        reports_in = {
            "openai": BackendFileReport(backend_name="openai", file_path="/cfg/inference/backends/openai.toml", is_valid=True),
            "anthropic": BackendFileReport(backend_name="anthropic", file_path="/cfg/inference/backends/anthropic.toml", is_valid=True),
        }
        mocker.patch(
            "pipelex.cli.commands.doctor_cmd.check_backend_files",
            return_value=(True, reports_in, "All backend files are valid"),
        )
        models_manager.setup.side_effect = InferenceBackendLibraryError(
            "Unknown key 'maxtokens' on model 'gpt-5' for backend 'openai': a per-model key that is not a "
            "model-spec field is sent as a request header and must contain a hyphen (e.g. 'anthropic-beta')",
            backend_name="openai",
        )

        healthy, _, reports = check_models(secrets_provider=SECRETS_PROVIDER)

        assert healthy is False
        assert reports["openai"].is_valid is False
        assert reports["anthropic"].is_valid is True
        assert reports["anthropic"].error_message is None

    @pytest.mark.usefixtures("healthy_backend_files")
    def test_an_active_profile_naming_no_profile_is_a_reported_finding(self, models_manager: Any) -> None:
        """The likeliest override typo — `active = "nope"` — is the routing library's own refusal, and the doctor must report it, not crash."""
        models_manager.setup.side_effect = RoutingProfileLibraryError("Active profile 'nope' not found in the routing profile library")

        healthy, message, reports = check_models(secrets_provider=SECRETS_PROVIDER)

        assert healthy is False
        assert "Active profile 'nope' not found" in message
        assert reports == {}

    @pytest.mark.usefixtures("healthy_backend_files")
    def test_global_pins_both_documents_as_base_plus_override(self, models_manager: Any, tmp_path: Path) -> None:
        """`--global` hands the model manager that directory's base and its own override, for both documents."""
        check_models(secrets_provider=SECRETS_PROVIDER, config_dir=tmp_path)

        kwargs = models_manager.setup.call_args.kwargs
        assert kwargs["backends_library_paths"] == [tmp_path / "inference" / "backends.toml", tmp_path / "inference" / "backends_override.toml"]
        assert kwargs["routing_profile_library_paths"] == [
            tmp_path / "inference" / "routing_profiles.toml",
            tmp_path / "inference" / "routing_profiles_override.toml",
        ]

    @pytest.mark.usefixtures("healthy_backend_files")
    def test_a_backends_document_that_does_not_parse_is_a_reported_finding(self, models_manager: Any) -> None:
        """The merged backends document failing to parse is the Models row's finding, not a crash."""
        models_manager.setup.side_effect = InferenceBackendLibraryValidationError(
            "Invalid inference backend library 'x' with overrides 'y': TOML parsing error"
        )

        healthy, message, reports = check_models(secrets_provider=SECRETS_PROVIDER)

        assert healthy is False
        assert "TOML parsing error" in message
        assert reports == {}

    def test_the_configured_secrets_provider_is_the_one_the_backends_are_checked_against(self, mocker: MockerFixture, models_manager: Any) -> None:
        """Not a provider of the doctor's own choosing: a deployment on another secrets method is diagnosed against its own secrets."""
        check_backend_files = mocker.patch(
            "pipelex.cli.commands.doctor_cmd.check_backend_files",
            return_value=(True, {}, "All backend files are valid"),
        )

        healthy, _, _ = check_models(secrets_provider=SECRETS_PROVIDER)

        assert healthy is True
        assert check_backend_files.call_args.kwargs["secrets_provider"] is SECRETS_PROVIDER
        assert models_manager.setup.call_args.kwargs["secrets_provider"] is SECRETS_PROVIDER

    def test_without_a_secrets_provider_nothing_is_checked_and_the_row_says_why(self, mocker: MockerFixture, models_manager: Any) -> None:
        check_backend_files = mocker.patch("pipelex.cli.commands.doctor_cmd.check_backend_files")

        healthy, message, reports = check_models(secrets_provider=None)

        assert healthy is False
        assert "the secrets provider did not build" in message
        assert reports == {}
        check_backend_files.assert_not_called()
        models_manager.setup.assert_not_called()

    @pytest.mark.usefixtures("healthy_backend_files")
    def test_a_provider_failing_on_a_lookup_is_a_row_finding_quoted_redacted(self, models_manager: Any) -> None:
        """An external provider may raise anything on a lookup: the row reports it, scrubbed, instead of the doctor stopping."""
        models_manager.setup.side_effect = ConnectionError(f"vault unreachable; request headers had Authorization: Bearer {VAULT_TOKEN}")

        healthy, message, _ = check_models(secrets_provider=SECRETS_PROVIDER)

        assert healthy is False
        assert message.startswith("Error checking models: the setup failed on a ConnectionError: vault unreachable")
        assert "Authorization: Bearer [REDACTED]" in message
        assert VAULT_TOKEN not in message

    @pytest.mark.usefixtures("healthy_backend_files")
    def test_a_credentials_error_quoting_the_providers_text_is_redacted_in_the_row(self, models_manager: Any) -> None:
        """The loader copies a provider's not-found text into its own error, so the row scrubs a Pipelex error too."""
        models_manager.setup.side_effect = InferenceBackendCredentialsError(
            credentials_error_type=InferenceBackendCredentialsErrorType.VAR_NOT_FOUND,
            backend_name="openai",
            key_name="api_key",
            message=f"Could not get variable 'OPENAI_API_KEY': vault said no to Authorization: Bearer {VAULT_TOKEN}",
        )

        healthy, message, _ = check_models(secrets_provider=SECRETS_PROVIDER)

        assert healthy is False
        assert "Authorization: Bearer [REDACTED]" in message
        assert VAULT_TOKEN not in message
