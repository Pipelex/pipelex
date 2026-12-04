"""Agent CLI check-model command -- validate a model reference and suggest alternatives."""

from typing import Annotated, Any

import typer

from pipelex.cli.agent_cli.commands.agent_cli_factory import make_pipelex_for_agent_cli
from pipelex.cli.agent_cli.commands.agent_output import CliOutputFormat, agent_argument_error, agent_error, agent_success, use_agent_cli_error_format
from pipelex.cogt.models.exceptions import ModelReferenceParseError
from pipelex.cogt.models.model_reference import ModelReference
from pipelex.cogt.models.model_reference_check import ModelCheckCategory
from pipelex.cogt.models.model_suggestion import KIND_LABELS, suggest_model_alternatives
from pipelex.pipelex import Pipelex
from pipelex.runtime_hub import get_model_deck


def _format_check_markdown(result: dict[str, Any]) -> str:
    """Format the check-model result as concise markdown."""
    name: str = result["name"]
    kind_label: str = result["kind"]
    category: str = result["model_type"]

    if result["valid"]:
        return f"{name} is a valid {category} {kind_label}."

    lines: list[str] = [f"{name} is not a valid {category} {kind_label}."]

    suggestions: list[str] = result.get("suggestions", [])
    if suggestions:
        lines.append("\nDid you mean:")
        for suggestion in suggestions:
            lines.append(f"- {suggestion}")

    cross_suggestions: list[str] = result.get("cross_collection_suggestions", [])
    if cross_suggestions:
        if not suggestions:
            lines.append("\nDid you mean:")
        else:
            lines.append("\nOr from a different collection:")
        for suggestion in cross_suggestions:
            lines.append(f"- {suggestion}")

    wrong_sigil_hints: list[str] = result.get("wrong_sigil_hints", [])
    for hint in wrong_sigil_hints:
        lines.append(f"\nNote: {hint}")

    return "\n".join(lines)


def agent_check_model_cmd(
    name: Annotated[
        str,
        typer.Argument(help="Model reference to check (e.g. $writing-creative, @best-gpt, gpt-4o)"),
    ],
    model_type: Annotated[
        ModelCheckCategory,
        typer.Option("--type", "-t", help="Model category: llm, extract, img_gen, search, judgment, transcription, speech_gen, doc_gen"),
    ],
    output_format: Annotated[
        CliOutputFormat,
        typer.Option("--format", help="Success output format: markdown (default) or json (structured)"),
    ] = CliOutputFormat.MARKDOWN,
    error_format: Annotated[
        CliOutputFormat | None,
        typer.Option("--error-format", help="Error output format: markdown or json (defaults to the program's --error-format, then to --format)"),
    ] = None,
) -> None:
    """Check if a model reference is valid and suggest alternatives if not.

    Parses the reference (with sigil prefix if present), validates it against the
    model deck by the rule a validation applies, and on failure provides fuzzy
    suggestions and wrong-sigil hints.
    """
    use_agent_cli_error_format(error_format=error_format, output_format=output_format)
    try:
        make_pipelex_for_agent_cli(needs_inference=False)

        model_deck = get_model_deck()
        ref = ModelReference.parse(name)
        resolved_model_type = model_type.model_type

        # The rule a validation and `GET /v1/models/check` apply: a bare name is a model of this type,
        # an alias of this type, or a waterfall of this type while model fallback is on.
        is_valid = model_deck.is_reference_defined(reference=ref, model_type=resolved_model_type)

        result: dict[str, Any] = {
            "success": True,
            "valid": is_valid,
            "name": name,
            "kind": KIND_LABELS[ref.kind],
            "model_type": str(model_type),
        }

        if not is_valid:
            suggestions, wrong_sigil_hints, cross_suggestions = suggest_model_alternatives(
                model_deck=model_deck, model_type=resolved_model_type, name=ref.name, kind=ref.kind
            )
            result["suggestions"] = suggestions
            result["wrong_sigil_hints"] = wrong_sigil_hints
            result["cross_collection_suggestions"] = cross_suggestions

        match output_format:
            case CliOutputFormat.JSON:
                agent_success(result)
            case CliOutputFormat.MARKDOWN:
                print(_format_check_markdown(result))
    except (SystemExit, typer.Exit):
        # `typer.Exit` is a `RuntimeError`, not a `SystemExit`: without it here, an error
        # `agent_error` has already reported is caught again below and reported twice.
        raise
    except ModelReferenceParseError as exc:
        agent_argument_error(f"Invalid model reference: {exc}", argument=name, reason="not a model reference", cause=exc)
    except Exception as exc:  # ruff: ignore[blind-except]
        # Agent CLI command boundary: agent_error() (NoReturn) converts any unexpected failure into its problem.
        agent_error(f"Failed to check model: {exc}", cause=exc)
    finally:
        Pipelex.teardown_if_needed()
