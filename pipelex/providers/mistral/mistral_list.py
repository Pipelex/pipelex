from __future__ import annotations

import importlib.util
from typing import TYPE_CHECKING, Any

from pipelex.runtime_hub import get_console
from pipelex.system.exceptions import MissingDependencyError
from pipelex.tools.misc.rich_extra import RICH_TABLE_MISSING_MESSAGE, require_rich

if TYPE_CHECKING:
    from pipelex.cogt.model_backends.backend import InferenceBackend


def list_mistral_models(
    *,
    sdk: str,
    backend_name: str,
    backend: InferenceBackend,
    flat: bool,
    any_listed: bool,
) -> None:
    """List the Mistral models the backend serves."""
    if importlib.util.find_spec("mistralai") is None:
        lib_name = "mistralai"
        lib_extra_name = "mistral"
        msg = (
            "The mistralai SDK is required in order to use Mistral models through the mistralai client. "
            "However, you can use Mistral models through bedrock directly "
            "by using the 'bedrock-mistral' llm family. (eg: bedrock-mistral-large)"
        )
        raise MissingDependencyError(
            lib_name,
            lib_extra_name,
            msg,
        )

    from pipelex.providers.mistral.mistral_llms import mistral_list_available_models  # ruff: ignore[import-outside-top-level]

    mistral_models = mistral_list_available_models(backend=backend)

    if flat:
        _display_mistral_models_flat(
            models=mistral_models,
            sdk=sdk,
            backend_name=backend_name,
            any_listed=any_listed,
        )
    else:
        _display_mistral_models_table(
            models=mistral_models,
            sdk=sdk,
            backend_name=backend_name,
        )


def _display_mistral_models_flat(
    models: list[Any],
    *,
    sdk: str,
    backend_name: str,
    any_listed: bool,
) -> None:
    """Display Mistral models in CSV format."""
    console = get_console()
    if not any_listed:
        console.print("model_id,max_context_length,sdk,backend")
    for mistral_model in models:
        max_ctx = str(mistral_model.max_context_length) if mistral_model.max_context_length else "N/A"
        console.print(f"{mistral_model.id},{max_ctx},{sdk},{backend_name}")


def _display_mistral_models_table(
    models: list[Any],
    *,
    sdk: str,
    backend_name: str,
) -> None:
    """Display Mistral models in table format."""
    require_rich(message=RICH_TABLE_MISSING_MESSAGE)
    from rich import box
    from rich.table import Table

    table = Table(
        title=f"Available Models for Backend '{backend_name}' (SDK: {sdk})",
        show_header=True,
        header_style="bold cyan",
        box=box.SQUARE_DOUBLE_HEAD,
    )
    table.add_column("Model ID", style="green")
    table.add_column("Max Context Length", style="yellow")

    for mistral_model in models:
        max_ctx = str(mistral_model.max_context_length) if mistral_model.max_context_length else "N/A"
        table.add_row(mistral_model.id, max_ctx)

    console = get_console()
    console.print("\n")
    console.print(table)
    console.print("\n")
