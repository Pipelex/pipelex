from typing import Any, ClassVar

from mthds.protocol.problem.models import ProblemLocation
from mthds.protocol.problem.registry import CoreCode
from typing_extensions import override

from pipelex.base_exceptions import PipelexError
from pipelex.cogt.exceptions import ModelChoiceNotFoundError
from pipelex.cogt.model_backends.model_type import ModelType
from pipelex.errors.error_code_declaration import ErrorCodeDeclaration, ErrorCodeSet, InheritsCause
from pipelex.errors.error_codes import ErrorCode
from pipelex.errors.problem import PipelexProblem, ProblemView, make_location
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.validation_error_types import PipeFactoryErrorType, PipeValidationErrorType


class PipeFactoryError(PipelexError):
    """Raised when a pipe cannot be created from a blueprint.

    This error includes structured data about the failure.

    Attributes:
        message: Human-readable error message
        error_type: The type of factory error
        pipe_code: The pipe code that failed to be created
        domain: The domain of the pipe
        missing_concept_code: The concept code that is missing (for MISSING_OUTPUT_CONCEPT errors)
        declared_concepts: List of concepts declared in the domain

    An unknown concept carries ``method.concept_unresolved``; any other factory refusal carries the residual
    ``method.schema_violation`` unless its raise site chooses a code, such as ``runtime.unexpected`` for a pipe
    type whose factory pipelex failed to register.
    """

    error_code = ErrorCodeSet(
        default=CoreCode.METHOD_SCHEMA_VIOLATION,
        others=(CoreCode.METHOD_CONCEPT_UNRESOLVED, CoreCode.RUNTIME_UNEXPECTED),
    )

    def __init__(
        self,
        message: str,
        error_type: PipeFactoryErrorType = PipeFactoryErrorType.UNKNOWN_FACTORY_ERROR,
        pipe_code: str | None = None,
        domain_code: str | None = None,
        missing_concept_code: str | None = None,
        declared_concepts: list[str] | None = None,
    ):
        self.error_type = error_type
        self.pipe_code = pipe_code
        self.domain_code = domain_code
        self.missing_concept_code = missing_concept_code
        self.declared_concepts = declared_concepts or []
        super().__init__(message)
        match error_type:
            case PipeFactoryErrorType.UNKNOWN_CONCEPT:
                self.with_error_code(CoreCode.METHOD_CONCEPT_UNRESOLVED)
            case PipeFactoryErrorType.UNKNOWN_FACTORY_ERROR:
                pass


class PipeVariableMultiplicityError(PipelexError, ValueError):
    """A concept spec whose multiplicity or presence marker does not parse.

    A ``ValueError`` too, since pydantic validators raise it and pydantic wraps nothing else.
    """

    error_code = CoreCode.METHOD_SCHEMA_VIOLATION


class DeclaredItemCountLimitError(PipelexError):
    """A method declares more items for one slot than the runtime allows.

    A count is declared by `Concept[N]` on an input or an output, or by a controller step's `nb_output = N`, and the
    runtime allows at most the maximum in force (`pipelex.core.pipes.declared_item_count`): a request's own, else
    `[interpreter.method_limits] max_declared_item_count`. The method is valid MTHDS: the limit is the runtime's, so the
    refusal carries `pipelex.deployment.declared_count_over_limit`, whose steps say a higher plan or configuration
    raises it. It is raised when a method loads for a validation or a run, before anything is built, again by a
    dry-run mock builder asked for a fixed count past the limit, so a path that skipped the load check cannot build them,
    and by a run's setup when the run's own `output_multiplicity` asks for more.

    Attributes:
        slot: Where the count is declared, as a caller reads it, such as "the input 'items' of the pipe 'summarize'".
        count: The count asked for.
        limit: The maximum in force.
    """

    error_code = PipelexErrorCode.DEPLOYMENT_DECLARED_COUNT_OVER_LIMIT

    def __init__(self, message: str, *, slot: str, count: int, limit: int):
        self.slot = slot
        self.count = count
        self.limit = limit
        super().__init__(message)

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"slot": self.slot, "count": self.count, "limit": self.limit}


class DryRunMockBudgetError(PipelexError):
    """A dry run of a method would build more mock items in all than the runtime's budget for one dry run.

    The maximum declared item count bounds one slot; this budget bounds their sum and their products, such as many
    inputs each declaring the maximum, or a batch over a list whose every branch builds another list. Every dry-run mock
    builder adds what it builds to one tally per validation or per run (`pipelex.core.pipes.declared_item_count`), and
    the one that would pass `[interpreter.method_limits] max_dry_run_mock_items` refuses before it builds anything. Like
    the declared count, it is the runtime's limit, so the refusal carries
    `pipelex.deployment.dry_run_mock_budget_exceeded`.

    Attributes:
        slot: What the builder was about to build, as a caller reads it, such as "the mock input 'items'".
        budget: The most mock items this runtime builds for one dry run.
    """

    error_code = PipelexErrorCode.DEPLOYMENT_DRY_RUN_MOCK_BUDGET_EXCEEDED

    def __init__(self, message: str, *, slot: str, budget: int):
        self.slot = slot
        self.budget = budget
        super().__init__(message)

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"slot": self.slot, "budget": self.budget}


class DryRunMockTextBudgetError(PipelexError):
    """A dry run of a method would build more characters of mock text in all than the runtime's budget for one dry run.

    The budget of mock items counts a text once, whatever its length, while a text field's `min_length` makes its mock up
    to `MAX_MOCK_TEXT_LENGTH` characters long, for every object holding the field. So every mock text adds its length to
    the same tally as the mock items (`pipelex.core.pipes.declared_item_count`), refused past
    `[interpreter.method_limits] max_dry_run_mock_text_characters` with
    `pipelex.deployment.dry_run_mock_text_budget_exceeded`.

    Attributes:
        slot: What the builder was building, as a caller reads it, such as "a dry run's mock text".
        budget: The most characters of mock text this runtime builds for one dry run.
    """

    error_code = PipelexErrorCode.DEPLOYMENT_DRY_RUN_MOCK_TEXT_BUDGET_EXCEEDED

    def __init__(self, message: str, *, slot: str, budget: int):
        self.slot = slot
        self.budget = budget
        super().__init__(message)

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"slot": self.slot, "budget": self.budget}


class PipeRunError(PipelexError):
    """A pipe failed while running, with the run mode and the pipe it failed in.

    Base of the run-failure family, and it sits here rather than with the pipe-run machinery because
    the kernel layer subclasses it: `PipeRunInputsError` and `OptionalValueAbsentError` in
    `core.pipes.inputs.exceptions` derive from it, so filing the base with the machinery put a
    module of `pipe_run` — and its whole import chain — inside every kernel import closure.

    A wrapper of an inference or a sub-pipe failure takes its cause's code; a raise site that finds the fault
    itself chooses it among the codes below.
    """

    error_code: ClassVar[ErrorCodeDeclaration] = InheritsCause(
        fallback=CoreCode.RUNTIME_UNEXPECTED,
        others=(
            CoreCode.MODEL_OUTPUT_SCHEMA_MISMATCH,
            CoreCode.PIPE_CONDITION_UNMATCHED,
            CoreCode.PIPE_CONDITION_REFUSED,
            CoreCode.PIPE_INPUT_UNRESOLVED,
            CoreCode.PIPE_OUTPUT_MULTIPLICITY,
            CoreCode.METHOD_FUNCTION_INVALID,
            CoreCode.METHOD_TEMPLATE_INVALID,
            CoreCode.METHOD_PIPE_UNRESOLVED,
            CoreCode.METHOD_SCHEMA_VIOLATION,
            CoreCode.METHOD_WIRING_INVALID,
            CoreCode.METHOD_NAME_CONFLICT,
            CoreCode.METHOD_OPTIONAL_UNHANDLED,
            CoreCode.METHOD_OUTPUT_MULTIPLICITY_MISMATCH,
        ),
    )

    def __init__(self, message: str, run_mode: PipeRunMode, pipe_code: str, field: str | None = None):
        self.run_mode = run_mode
        self.pipe_code = pipe_code
        # The field of the pipe the failure is located on, as the bundle writes it, when one field is at fault.
        self.field = field
        super().__init__(message)

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"pipe": self.pipe_code}

    @override
    def problem_location(self) -> ProblemLocation | None:
        return make_location(pipe=self.pipe_code, field=self.field)


class PipeOperatorModelChoiceError(PipelexError):
    """Raised by a pipe operator (``PipeLLM``, ``PipeStructure``, ``PipeImgGen``, ``PipeExtract``, ``PipeSearch``, ``PipeJudge``)
    when it is built from its blueprint and a model field names a model the model deck does not define, or a
    bare handle the deck serves only as another model type (an LLM named in a ``PipeImgGen``, for instance).
    Bundle validation reports it as an invalid verdict whose item has the error type ``unknown_model``,
    and a run, which loads its bundle before any pipe runs, refuses the bundle with that same verdict.

    The pipe operator raises it from the ``ModelChoiceNotFoundError`` its deck check raised, located on
    the pipe (its code, type and domain) and on the field (``model``, or ``model_to_structure`` on a
    ``PipeLLM``), and the library load adds the file the pipe is declared in. Every pipe type that names
    a model raises this same error, so every one of them gives the same verdict item.

    The message names the pipe and the field, then keeps the deck check's sentence and its suggestions; the
    problem gives the reference as written, the model type and the suggestions as parameters, and the pipe and
    the field as its location.

    It takes the code of the deck check's refusal it locates: ``model.unknown`` for a reference the deck
    does not define, ``model.capability_unsupported`` for a bare handle the deck serves only as another
    model type, and ``model.unknown`` when it has no such cause.
    """

    error_code = InheritsCause(fallback=CoreCode.MODEL_UNKNOWN)

    def __init__(
        self,
        message: str,
        *,
        pipe_type: str,
        pipe_code: str,
        domain_code: str,
        field_name: str,
        model_type: ModelType,
        model_choice: str,
        suggestions: list[str] | None = None,
        source: str | None = None,
    ):
        self.pipe_type = pipe_type
        self.pipe_code = pipe_code
        self.domain_code = domain_code
        self.field_name = field_name
        self.model_type = model_type
        # The reference exactly as the author wrote it (``gpt-5.1``, ``@best-sonet``, ``$writting-factual``).
        self.model_choice = model_choice
        # The deck's close matches of the same kind, each spelled as a reference the field accepts.
        self.suggestions = suggestions or []
        # The file declaring the pipe. The operator does not know it — pipes carry no source — so the
        # library load fills it from the crate's source map before the error leaves the load loop.
        self.source = source
        super().__init__(message)

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"model": self.model_choice, "model_type": self.model_type, "suggestions": self.suggestions, "pipe": self.pipe_code}

    @override
    def problem_location(self) -> ProblemLocation | None:
        return make_location(pipe=self.pipe_code, field=self.field_name, file=self.source)

    @classmethod
    def make_from_model_choice_not_found(
        cls,
        *,
        model_choice_error: ModelChoiceNotFoundError,
        pipe_type: str,
        pipe_code: str,
        domain_code: str,
        field_name: str,
    ) -> "PipeOperatorModelChoiceError":
        """Locate the deck check's refusal on the pipe and the field that named the model."""
        message = f"Pipe '{pipe_code}' ({pipe_type}), field '{field_name}': {model_choice_error.message}"
        return cls(
            message,
            pipe_type=pipe_type,
            pipe_code=pipe_code,
            domain_code=domain_code,
            field_name=field_name,
            model_type=model_choice_error.model_type,
            model_choice=model_choice_error.model_choice,
            suggestions=list(model_choice_error.suggestions),
        )


class PipeLoadRefusalError(PipelexError):
    """Raised by the library load when building one pipe of a bundle raises a refusal of the caller's input
    that carries no locator of its own. It names the pipe and its file, and bundle validation reports it
    as an invalid verdict.

    The load raises it ``from`` the refusal, so the original stays the ``__cause__``. Bundle validation
    turns it into one ``pipe_validation`` item carrying the pipe code, the domain and the source, with no
    ``error_type``, since the refusal has no closed code. Only an ``input``-domained refusal is wrapped: a
    fault of the configuration or of the runtime keeps its own identity and stays a no-verdict fault.

    Its message names the pipe and gives the refusal's own message, for the operator; the caller reads the
    sentence the refusal's code renders. It takes the code of the refusal it wraps.
    """

    error_code = InheritsCause(fallback=CoreCode.METHOD_SCHEMA_VIOLATION)

    def __init__(self, message: str, *, pipe_code: str, domain_code: str, source: str | None):
        self.pipe_code = pipe_code
        self.domain_code = domain_code
        self.source = source
        super().__init__(message)

    @override
    def problem_params(self) -> dict[str, Any]:
        # Its own code is its fallback, taken only when the refusal it wraps carries none: the pipe's whole declaration.
        return {"pipe": self.pipe_code, "field_path": f"pipe.{self.pipe_code}", "finding": "the pipe could not be built from its declaration"}

    @override
    def problem_location(self) -> ProblemLocation | None:
        return make_location(pipe=self.pipe_code, file=self.source)

    @classmethod
    def make_from_refusal(cls, *, refusal: PipelexError, pipe_code: str, domain_code: str, source: str | None) -> "PipeLoadRefusalError":
        """Locate a refusal on the pipe being built."""
        message = f"Pipe '{pipe_code}' could not be loaded: {refusal.message}"
        return cls(message, pipe_code=pipe_code, domain_code=domain_code, source=source)


def caller_refusal(*, refusal: PipelexError, pipe_code: str | None = None) -> PipelexProblem:
    """The problem a refusal makes for a caller, located at the pipe that met it when the refusal does not name it.

    Args:
        refusal: The refusal.
        pipe_code: The pipe that met the refusal, which names the pipe parameter of a code that declares one.

    Returns:
        The refusal's problem in the caller's view.
    """
    return refusal.to_problem(view=ProblemView.CALLER, failure_location=make_location(pipe=pipe_code))


def refusal_detail(*, refusal: PipelexError, pipe_code: str | None = None) -> str:
    """The sentence a refusal's code renders for a caller, the text an item of a verdict built from a raised refusal carries.

    A verdict is read by the caller, so an item taken from a refusal never carries the refusal's own message,
    which is the operator's diagnostics: it carries the code's ``detail``, rendered from the parameters a caller
    may read, the pipe that met the refusal included when it is given.
    """
    return caller_refusal(refusal=refusal, pipe_code=pipe_code).detail


def pipe_validation_error_code(*, error_type: PipeValidationErrorType | None) -> ErrorCode:
    """The code of a pipe validation refusal of a type, ``method.schema_violation`` for one with no type."""
    match error_type:
        case PipeValidationErrorType.MISSING_INPUT_VARIABLE:
            return CoreCode.METHOD_INPUT_UNDECLARED
        case PipeValidationErrorType.EXTRANEOUS_INPUT_VARIABLE:
            return CoreCode.METHOD_INPUT_UNUSED
        case PipeValidationErrorType.INPUT_STUFF_SPEC_MISMATCH:
            return CoreCode.METHOD_INPUT_CONCEPT_MISMATCH
        case PipeValidationErrorType.INADEQUATE_OUTPUT_CONCEPT | PipeValidationErrorType.LLM_OUTPUT_CANNOT_BE_IMAGE:
            return CoreCode.METHOD_OUTPUT_CONCEPT_MISMATCH
        case PipeValidationErrorType.INADEQUATE_OUTPUT_MULTIPLICITY:
            return CoreCode.METHOD_OUTPUT_MULTIPLICITY_MISMATCH
        case PipeValidationErrorType.LLM_SETTING_REFUSED_BY_MODEL:
            return CoreCode.MODEL_CAPABILITY_UNSUPPORTED
        case PipeValidationErrorType.INVALID_PIPE_CODE_SYNTAX | PipeValidationErrorType.INVALID_INPUT_NAME:
            return CoreCode.METHOD_IDENTIFIER_INVALID
        case PipeValidationErrorType.UNKNOWN_PIPE_TYPE | PipeValidationErrorType.MISSING_PIPE_TYPE:
            return CoreCode.METHOD_PIPE_TYPE_INVALID
        case PipeValidationErrorType.BATCH_ITEM_NAME_COLLISION | PipeValidationErrorType.NATIVE_CONCEPT_REDECLARATION:
            return CoreCode.METHOD_NAME_CONFLICT
        case PipeValidationErrorType.BINDING_STEP_INVALID:
            return CoreCode.METHOD_BINDING_STEP_INVALID
        case PipeValidationErrorType.BINDING_PATH_UNRESOLVED:
            return CoreCode.METHOD_FIELD_PATH_UNRESOLVED
        case PipeValidationErrorType.OPTIONAL_MARKER_INVALID:
            return CoreCode.METHOD_OPTIONAL_MARKER_INVALID
        case (
            PipeValidationErrorType.OPTIONAL_NOT_HANDLED
            | PipeValidationErrorType.OPTIONAL_OUTPUT_REQUIRED
            | PipeValidationErrorType.OPTIONAL_INPUT_UNGUARDED
            | PipeValidationErrorType.OPTIONAL_BRANCH_REQUIRED_FIELD
            | PipeValidationErrorType.OPTIONAL_INPUT_REQUIRED_FIELD
        ):
            return CoreCode.METHOD_OPTIONAL_UNHANDLED
        case PipeValidationErrorType.TEMPLATE_PRIVATE_NAME:
            return CoreCode.METHOD_TEMPLATE_PRIVATE_NAME
        case PipeValidationErrorType.OPTIONAL_FORCE_REDUNDANT:
            return CoreCode.METHOD_OPTIONAL_FORCE_REDUNDANT
        case PipeValidationErrorType.INPUT_PRESENCE_VACUOUS:
            return CoreCode.METHOD_INPUT_PRESENCE_VACUOUS
        case PipeValidationErrorType.UNRESOLVED_CONCEPT:
            return CoreCode.METHOD_CONCEPT_UNRESOLVED
        case PipeValidationErrorType.UNRESOLVED_PIPE_DEPENDENCY:
            return CoreCode.METHOD_PIPE_UNRESOLVED
        case PipeValidationErrorType.UNRESOLVED_PACKAGE_DEPENDENCY:
            return CoreCode.METHOD_DEPENDENCY_MISSING
        case PipeValidationErrorType.UNEXPORTED_PIPE_DEPENDENCY:
            return CoreCode.METHOD_PIPE_NOT_EXPORTED
        case PipeValidationErrorType.UNKNOWN_MODEL:
            return CoreCode.MODEL_UNKNOWN
        case PipeValidationErrorType.PIPE_FUNC_FUNCTION_REFUSED:
            return CoreCode.METHOD_FUNCTION_INVALID
        case PipeValidationErrorType.CONTRACT_FACT_INVALID:
            return CoreCode.METHOD_CONTRACT_FACT_INVALID
        case PipeValidationErrorType.CHOICE_OPTION_DUBIOUS:
            return CoreCode.METHOD_CHOICE_OPTION_DUBIOUS
        case PipeValidationErrorType.UNKNOWN_VALIDATION_ERROR | None:
            return CoreCode.METHOD_SCHEMA_VIOLATION


# The name a refusal gives a pipe's own output where its code names an input or an output: the field that declares it.
PIPE_OUTPUT_NAME = "output"


class PipeValidationError(PipelexError, ValueError):
    """A pipe that breaks a rule of the language or of its pipe type, found when the bundle is validated.

    Its code follows its ``error_type`` (:func:`pipe_validation_error_code`), and a raise site whose refusal the
    type does not name chooses one of the codes the class declares. A ``ValueError`` too, since the blueprint
    validators raise it and pydantic wraps nothing else.
    """

    error_code = ErrorCodeSet(
        default=CoreCode.METHOD_SCHEMA_VIOLATION,
        others=(
            CoreCode.METHOD_INPUT_UNDECLARED,
            CoreCode.METHOD_INPUT_UNUSED,
            CoreCode.METHOD_INPUT_CONCEPT_MISMATCH,
            CoreCode.METHOD_OUTPUT_CONCEPT_MISMATCH,
            CoreCode.METHOD_OUTPUT_MULTIPLICITY_MISMATCH,
            CoreCode.METHOD_IDENTIFIER_INVALID,
            CoreCode.METHOD_PIPE_TYPE_INVALID,
            CoreCode.METHOD_NAME_CONFLICT,
            CoreCode.METHOD_BINDING_STEP_INVALID,
            CoreCode.METHOD_FIELD_PATH_UNRESOLVED,
            CoreCode.METHOD_OPTIONAL_MARKER_INVALID,
            CoreCode.METHOD_OPTIONAL_UNHANDLED,
            CoreCode.METHOD_TEMPLATE_PRIVATE_NAME,
            CoreCode.METHOD_OPTIONAL_FORCE_REDUNDANT,
            CoreCode.METHOD_INPUT_PRESENCE_VACUOUS,
            CoreCode.METHOD_CONCEPT_UNRESOLVED,
            CoreCode.METHOD_PIPE_UNRESOLVED,
            CoreCode.METHOD_DEPENDENCY_MISSING,
            CoreCode.METHOD_PIPE_NOT_EXPORTED,
            CoreCode.METHOD_FUNCTION_INVALID,
            CoreCode.METHOD_WIRING_INVALID,
            CoreCode.METHOD_CONTRACT_FACT_INVALID,
            CoreCode.METHOD_CHOICE_OPTION_DUBIOUS,
            CoreCode.MODEL_UNKNOWN,
            CoreCode.MODEL_CAPABILITY_UNSUPPORTED,
            CoreCode.RUNTIME_UNEXPECTED,
        ),
    )

    def __init__(
        self,
        message: str,
        error_type: PipeValidationErrorType | None = None,
        domain_code: str | None = None,
        pipe_code: str | None = None,
        variable_names: list[str] | None = None,
        required_concept_codes: list[str] | None = None,
        provided_concept_code: str | None = None,
        expected_output_ref: str | None = None,
        expected_inputs: dict[str, str] | None = None,
        declared_inputs: dict[str, str] | None = None,
        file_path: str | None = None,
        explanation: str | None = None,
        redundant_input_name: str | None = None,
        dropped_input_marker: str | None = None,
        root_input_marker: str | None = None,
        field_name: str | None = None,
        model_reference: str | None = None,
    ):
        self.error_type = error_type
        self.domain_code = domain_code
        self.pipe_code = pipe_code
        self.variable_names = variable_names
        self.required_concept_codes = required_concept_codes
        self.provided_concept_code = provided_concept_code
        # The output ref the pipe should declare (full bundle representation: concept +
        # multiplicity + presence marker), set only where the validator knows the correct
        # value at detection time — the semantic fact the fix planner translates into a
        # suggested fix.
        self.expected_output_ref = expected_output_ref
        # The full inputs mapping the pipe should declare (variable name → bundle-representation
        # ref), set only at the controller input-drift raise sites where ``needed_inputs()`` is
        # in hand — the semantic fact the fix planner translates into a sync-controller-inputs fix.
        # ``declared_inputs`` is the pipe's current declaration rendered the same way, so the
        # planner (pure, no file access) can emit a minimal diff instead of a table rewrite.
        self.expected_inputs = expected_inputs
        self.declared_inputs = declared_inputs
        # A dotted input name whose root the same `inputs` table also declares, set only at the
        # input-name check when that holds — the semantic fact the fix planner translates into
        # deleting the key, since the declared root already supplies every field a template reads.
        self.redundant_input_name = redundant_input_name
        # Set beside `redundant_input_name` only when deleting that key would change its root's contract: the
        # marker the key declares (`!`, `[]`, or the empty string for a plain single value), which, as the last
        # declaration under its root, set the root's presence and multiplicity. The fix planner then offers the
        # deletion as unsafe.
        self.dropped_input_marker = dropped_input_marker
        # Set together with `dropped_input_marker`: the marker the root declares, written the same way. The warning
        # compares the two markers' multiplicity and presence apart, so it names only the part the deletion drops.
        self.root_input_marker = root_input_marker
        # The pipe's field the refusal is about, set where one field is at fault (`model` or `model_to_structure`
        # for a model setting its model refuses), and the model reference that field holds, as the author wrote it.
        self.field_name = field_name
        self.model_reference = model_reference
        self.file_path = file_path
        self.explanation = explanation
        super().__init__(message)
        self.with_error_code(pipe_validation_error_code(error_type=error_type))

    @override
    def problem_params(self) -> dict[str, Any]:
        # The facts every refusal of a pipe holds; its raise site gives the others its code requires with `with_params`.
        return {"pipe": self.pipe_code, "variables": self.variable_names, "model": self.model_reference}

    def desc(self) -> str:
        msg = f"{self.error_type} • domain_code='{self.domain_code}'"
        if self.pipe_code:
            msg += f" • pipe='{self.pipe_code}'"
        if self.variable_names:
            msg += f" • variable='{self.variable_names}'"
        if self.required_concept_codes:
            msg += f" • required_concept_codes='{self.required_concept_codes}'"
        if self.provided_concept_code:
            msg += f" • provided_concept_code='{self.provided_concept_code}'"
        if self.expected_output_ref:
            msg += f" • expected_output_ref='{self.expected_output_ref}'"
        if self.expected_inputs:
            msg += f" • expected_inputs='{self.expected_inputs}'"
        if self.declared_inputs:
            msg += f" • declared_inputs='{self.declared_inputs}'"
        if self.redundant_input_name:
            msg += f" • redundant_input_name='{self.redundant_input_name}'"
        if self.dropped_input_marker is not None:
            msg += f" • dropped_input_marker='{self.dropped_input_marker}'"
        if self.root_input_marker is not None:
            msg += f" • root_input_marker='{self.root_input_marker}'"
        if self.file_path:
            msg += f" • file='{self.file_path}'"
        if self.explanation:
            msg += f" • explanation='{self.explanation}'"
        return msg
