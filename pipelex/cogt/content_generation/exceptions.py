from typing import Any

from mthds.protocol.problem.registry import CoreCode
from typing_extensions import override

from pipelex.base_exceptions import PipelexError


class NeitherUrlNorDataError(PipelexError):
    """A generated image a provider returned with neither a URL nor data."""

    error_code = CoreCode.PROVIDER_RESPONSE_INVALID


class MockUsageOnLiveRunError(PipelexError, ValueError):
    """A run asking for synthetic usage, which only a dry run reports, on a live run.

    A ``ValueError`` too, because the model validators of ``CogtRunParams`` and ``PipeRunParams`` raise it and pydantic
    wraps only a ``ValueError`` into its validation error.
    """

    error_code = CoreCode.REQUEST_INVALID


class UnsupportedSchemaError(PipelexError):
    """A JSON schema a class cannot be rebuilt from: a shape outside the subset the builder supports, or past one of its caps.

    The schema always comes from a pipelex class's own ``model_json_schema()``, shipped to a worker beside a structured
    generation, so a shape outside the subset is a defect of ours to fix in the builder, never the method author's; and
    a schema past the caps, or naming a field no class can hold, can only be a malformed payload. Either way the step
    fails.
    """

    error_code = CoreCode.RUNTIME_UNEXPECTED


class DryRunObjectFidelityError(PipelexError):
    """Raised when a dry-run synthetic object fails re-validation against its original class.

    The dry object leaf mock builds its instance from the **schema-reconstructed** class (the leaf
    carries only the JSON schema, not the original class). ``ContentGenerator.make_object`` then
    re-validates that data against the **original** class. Invariants no JSON schema carries — custom
    ``@field_validator`` / ``@model_validator`` logic — are absent from the reconstructed
    class, so polyfactory can fill a value the reconstructed class accepts but the original rejects. This
    turns an opaque mid-run ``pydantic.ValidationError`` into a clear, actionable message that names the
    class and the remedy. Scoped to the dry path only: a LIVE provider's invalid output keeps its existing
    ``ValidationError`` behavior.
    """

    # The method's output concept enforces an invariant the schema round-trip drops; its author fixes it by
    # declaring `examples` / `mock_format` on the offending fields, not a server-side fault.
    error_code = CoreCode.METHOD_MOCK_UNSATISFIABLE

    @classmethod
    def for_object_class(cls, object_class_name: str) -> "DryRunObjectFidelityError":
        """Build the fidelity error for a named output object class (e.g. ``"InvoiceLine"``)."""
        return cls(
            f"The dry-run leaf mock built a synthetic '{object_class_name}' that failed re-validation against "
            "the original class: the mock is generated from the JSON schema, which can drop invariants the class "
            "enforces (custom validators, json_schema_extra format/pattern hints). Declare `examples` or "
            "`mock_format` on the constrained fields so the mock factory produces valid values."
        )


class OutputStructureSchemaError(PipelexError):
    """Raised when an output structure class cannot produce the JSON schema a structured leaf needs.

    Every structured leaf ultimately describes the caller's output class to a provider as JSON Schema, so
    a class pydantic cannot describe cannot drive one — an ``arbitrary_types_allowed`` field, or an opaque
    type carrying only ``__get_pydantic_core_schema__``, makes ``model_json_schema()`` raise.

    The dry run has to be the place that says so. Polyfactory will happily mock such a class, so nothing
    else on the dry path notices, and pydantic's own ``PydanticInvalidForJsonSchema`` is a bare
    ``RuntimeError``: raised live, inside the worker, it carries no model attribution, no remedy and no
    error identity. Surfacing it here turns a mid-run crash into a ``pipelex validate`` failure that names
    the class.
    """

    # The method's output concept uses a type pydantic cannot describe as JSON Schema; its author fixes it by
    # changing the field or teaching the type `__get_pydantic_json_schema__`.
    error_code = CoreCode.METHOD_CONCEPT_INVALID

    @classmethod
    def for_object_class(cls, *, object_class_name: str, reason: str) -> "OutputStructureSchemaError":
        """Build the schema error for a named output object class (e.g. ``"InvoiceLine"``)."""
        return cls(
            f"The output structure '{object_class_name}' cannot produce a JSON schema, so it cannot be used as a "
            f"structured output: {reason}. Every structured leaf describes your output class to the provider as "
            "JSON Schema. Replace the field whose type pydantic cannot describe, or give that type a "
            "`__get_pydantic_json_schema__`."
        )


class DryRunMockBuildError(PipelexError):
    """Raised when building a leaf mock object fails (polyfactory build or model validation).

    The leaf mock builds objects via polyfactory from whichever class the leaf resolved: the caller's
    real class in-process, the schema-reconstructed one on a worker. In-process is the common trigger,
    because the real class carries every invariant the schema round-trip would have dropped — so a
    constraint polyfactory cannot satisfy fails here rather than surviving into
    :class:`DryRunObjectFidelityError`. The build
    already tried its few other mocks, the same on every call, so running it again (e.g. Temporal
    activity retries) can never succeed: it is
    surfaced as a typed ``PipelexError``, which the activity error boundary converts to a terminal
    ``ApplicationError``. The message names the class and the remedy: declare ``examples`` or
    ``mock_format`` on fields whose constraints polyfactory cannot satisfy from the schema alone.
    """

    # The method's output concept has field constraints the mock factory cannot satisfy; its author fixes it
    # by declaring `examples` / `mock_format` on those fields, not a server fault.
    error_code = CoreCode.METHOD_MOCK_UNSATISFIABLE

    @classmethod
    def for_object_class(cls, object_class_name: str) -> "DryRunMockBuildError":
        """Build the mock-build error for a named output object class (e.g. ``"InvoiceLine"``)."""
        return cls(
            f"Failed to build a mock '{object_class_name}' for the dry/mocked inference leaf: polyfactory "
            "could not produce an instance that satisfies the class constraints. Declare `examples` or "
            "`mock_format` on the constrained fields so the mock factory produces valid values."
        )


# The component a misconfigured orchestrator plugin is reported under, as a table reader's is.
AUDIO_GENERATOR_COMPONENT = "runtime.plugins"


class AudioGeneratorMisconfiguredError(PipelexError):
    """Raised by a content generator that cannot transcribe a recording or generate speech, which a step asked for.

    A fault of the deployment, ``runtime.misconfigured``: the orchestrator's content generator predates the
    transcription and speech generation families, and the plugin providing it must be updated.
    """

    error_code = CoreCode.RUNTIME_MISCONFIGURED

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"component": AUDIO_GENERATOR_COMPONENT}


# The component a content generator predating the file-head read is reported under, as an audio generator's is.
FILE_HEAD_READER_COMPONENT = "runtime.plugins"


class FileHeadReaderMisconfiguredError(PipelexError):
    """Raised by a content generator that cannot read the first bytes of files, which a step judging file formats asked for.

    A fault of the deployment, ``runtime.misconfigured``: the orchestrator's content generator predates the
    ``read_file_heads`` leaf, and the plugin providing it must be updated.
    """

    error_code = CoreCode.RUNTIME_MISCONFIGURED

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"component": FILE_HEAD_READER_COMPONENT}
