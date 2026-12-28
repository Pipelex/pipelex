from typing import Any

from pydantic import BaseModel, Field, SkipValidation

from pipelex.errors.error_codes import ErrorCode
from pipelex.validation_error_types import PipeFactoryErrorType, PipeValidationErrorType


class PipeFactoryErrorData(BaseModel):
    """Structured error data for Pipe factory errors.

    This model captures errors raised during pipe creation from blueprints.
    """

    # === Error Classification ===
    error_type: PipeFactoryErrorType = Field(
        description="Type of pipe factory error",
    )

    # === Source Context ===
    domain_code: str | None = Field(default=None, description="Domain where error occurred")

    # === Entity Context (what failed) ===
    pipe_code: str | None = Field(default=None, description="Pipe code that failed to be created")
    missing_concept_code: str | None = Field(default=None, description="The concept code that is missing")
    declared_concepts: list[str] = Field(default_factory=list, description="List of concepts declared in the domain")

    # === Error Details ===
    message: str = Field(description="Human-readable error message")


class PipelexBundleBlueprintValidationErrorData(BaseModel):
    """Structured validation error data for bundle blueprint validation errors.

    This model captures information about validation errors that occur during
    blueprint validation (before pipe instantiation).

    Lives here rather than beside the parser that raises it: `pipeline/` and `libraries/`
    carry it into every kernel-layer import closure, so an interpreter-layer home would
    make the boundary the closure test guards unenforceable. It is the third of the three
    structured error-data models in this module, all keyed on `PipeValidationErrorType`.
    """

    error_type: PipeValidationErrorType | None = None
    domain_code: str | None = None
    source: str | None = None
    pipe_code: str | None = None
    concept_code: str | None = None
    message: str
    variable_names: list[str] | None = None

    # The bundle-root dot path of the failing field, set on an error the categorizer does not know,
    # so the item keeps the location its pydantic ``loc`` named (``pipe.<code>.<field>``).
    field_path: str | None = None

    # The dot path of the failing field inside the table of the pipe ``pipe_code`` names, set when a blueprint-stage
    # ``PipeValidationError`` names its field: ``input_item_name`` on a PipeBatch, or ``steps.0.batch_as`` on a step.
    field_name: str | None = None

    # The 1-based position where a TOML syntax error was found, in the file ``source`` names or in
    # the submitted content when there is none.
    line: int | None = None
    column: int | None = None

    # The bare codes of the concepts the validated bundle declares in ``domain_code``, set on an
    # ``unresolved_concept`` error so the author sees what the reference could have named. Every error about one domain
    # holds the same list, which ``SkipValidation`` keeps shared rather than copied for each.
    declared_concepts: SkipValidation[list[str] | None] = None

    # The name an ``invalid_pipe_code_syntax`` error is about, as the method writes it: the declaration key, or the
    # ``main_pipe`` value, which ``field_path`` (``main_pipe``) tells apart.
    identifier_name: str | None = None

    # The pipe reference that names nothing, set on an ``unresolved_pipe_dependency`` error: the bundle's ``main_pipe``
    # naming no pipe the bundle defines, which ``field_path`` (``main_pipe``) locates.
    missing_pipe_code: str | None = None

    # The parameters of the item's code its raise site knows about this one item, by the registry's names, for an
    # error no ``error_type`` classifies, which takes the code of the refusal it rides: they take precedence over the
    # refusal's own, which describe its first fault. A refusal of several lines of a ``requirements.txt`` names each
    # line's requirement here.
    params: dict[str, Any] | None = None

    # The namespace-stripped bare code for a strippable same-domain over-qualified pipe code
    # (``strip-namespace`` enrichment). Present only when the fix planner can act; ``pipe_code``
    # discriminates the two raise sites — set to the offending dotted code for a declaration-key
    # rename, ``None`` for a ``main_pipe`` value strip (which is a root ``set_key``, not a rename).
    stripped_pipe_code: str | None = None

    # A dotted input name whose root the same `inputs` table also declares (``delete-redundant-dotted-input``
    # enrichment), set on an ``invalid_input_name`` error only when it holds: the declared root already
    # supplies every field a template reads through it, so the planner can delete the key. A lone dotted
    # name or a malformed one leaves it unset, because its repair is the author's to choose.
    redundant_input_name: str | None = None

    # Set beside ``redundant_input_name`` only when deleting that key would change its root's contract: the marker
    # the key declares, as MTHDS writes it after the concept (``!``, ``[]``, or the empty string for a plain single
    # value). As the last declaration under its root, the key set the root's presence and multiplicity, so the
    # planner offers the deletion as unsafe. Unset, the deletion is safe.
    dropped_input_marker: str | None = None

    # Set together with ``dropped_input_marker``: the marker the root declares, written the same way. The planner's
    # warning compares the two markers' multiplicity and presence apart, and names only the part that differs.
    root_input_marker: str | None = None

    # Set beside ``redundant_input_name`` only when the root's declared concept does not hold the field the dotted key named,
    # as the binding walk over the bundle's own concepts finds: the walk's refusal. Deleting the key would then leave the
    # root typed by a concept that lacks the field, so the planner offers the deletion as unsafe, whatever the markers say.
    redundant_input_unwalkable_reason: str | None = None


class PipesAndConceptValidationErrorData(BaseModel):
    """Structured validation error data for Pipe/Concept validation errors.

    This model captures validation errors raised by Pipe or Concept classes during
    their validation (NOT blueprint validation errors).

    These errors come from:
    - PipeAbstract and its subclasses (PipeLLM, PipeExtract, etc.)
    - Concept validation
    """

    # === Source Context ===
    domain_code: str | None = Field(default=None, description="Domain where error occurred")
    source: str | None = Field(default=None, description="Source file path")

    # === Entity Context (what failed) ===
    pipe_code: str | None = Field(default=None, description="Pipe code if error is in a pipe")
    concept_code: str | None = Field(default=None, description="Concept code if error is in a concept")
    missing_pipe_code: str | None = Field(
        default=None, description="Referenced pipe code that does not resolve (for unresolved pipe-dependency errors)"
    )
    field_name: str | None = Field(default=None, description="Specific field that failed")

    # === Error Classification ===
    # ``None`` for a refusal no closed code fits: a load-time refusal located on a pipe but carrying no
    # code of its own (the general arm of the bundle-loading cascade), exactly as the parse-level
    # residual carries none rather than a code that would claim to know which fault occurred.
    error_type: PipeValidationErrorType | None = Field(
        default=None,
        description="Type of pipe/concept validation error, or None when no closed code fits the refusal",
    )

    # === Error Details ===
    message: str = Field(description="Human-readable error message")
    field_path: str = Field(description="Path to field in dot notation")

    # === Variable names for input/output errors ===
    variable_names: list[str] | None = Field(default=None, description="Variable names (for input errors)")

    # === Declared concepts (for unresolved_concept errors) ===
    # Shared by every error about one domain, as the blueprint error data's.
    declared_concepts: SkipValidation[list[str] | None] = Field(
        default=None,
        description="The bare codes of the concepts the validated bundle declares in the domain the reference was looked up in",
    )

    # === Enriched expected value (for output-mismatch errors) ===
    expected_output_ref: str | None = Field(
        default=None,
        description="The output ref the pipe should declare (bundle representation), set when the validator knows the correct value",
    )

    # === Enriched expected inputs mapping (for controller input-drift errors) ===
    expected_inputs: dict[str, str] | None = Field(
        default=None,
        description="The full inputs mapping the pipe should declare (variable name → bundle-representation ref), "
        "set when the validator knows the correct value",
    )
    declared_inputs: dict[str, str] | None = Field(
        default=None,
        description="The pipe's currently declared inputs mapping, rendered like expected_inputs, "
        "so a fix planner can diff the two without file access",
    )

    # === Model locators: all three on unknown_model errors, model_reference alone on llm_setting_refused_by_model errors ===
    model_reference: str | None = Field(default=None, description="The model reference exactly as the author wrote it")
    model_type: str | None = Field(default=None, description="The model type the field takes (llm, text_extractor, img_gen, search)")
    suggestions: list[str] | None = Field(
        default=None,
        description="The deck's close matches of the same kind, each spelled as a reference the field accepts",
    )

    # === The parameters of the item's code its raise site gave, by the registry's names ===
    params: dict[str, Any] | None = Field(
        default=None,
        description="The parameters of the item's code the raise site knows beside the locators above, those a caller may read",
    )


class DryRunFailureErrorData(BaseModel):
    """Structured error data for one pipe whose dry run failed.

    The dry-run sweep records one per failing pipe, located at the innermost pipe that failed: a
    failure that makes an enclosing controller fail for the same cause is kept once, at the pipe
    where it happened. ``code`` is the failure's own code, which decides whether the failure is the
    method's (an invalid verdict) or a fault no verdict may carry. ``message`` names the pipe and gives
    the sentence the code renders for a caller, never the failure's own message, because the verdict
    that carries it is read by the caller, and ``params`` holds the parameters that sentence was rendered
    from, so that the verdict's item renders it again whole.
    """

    code: ErrorCode = Field(description="The code of the pipe's failure")
    pipe_code: str | None = Field(default=None, description="Bare code of the pipe whose dry run failed")
    domain_code: str | None = Field(default=None, description="Domain of the pipe whose dry run failed")
    source: str | None = Field(default=None, description="Source file of the pipe, when the library knows it")
    message: str = Field(description="The pipe's failure, in the sentence its code renders for a caller")
    params: dict[str, Any] | None = Field(default=None, description="The parameters the code's sentences are rendered from, those a caller may read")
