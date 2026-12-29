import re
from collections.abc import Collection
from typing import Any, ClassVar, NamedTuple, Self, TypeVar, cast

from mthds.protocol.problem.models import ProblemItem, ProblemLocation
from mthds.protocol.problem.registry import CoreCode, MethodNameConflictConflict
from typing_extensions import override

from pipelex.base_exceptions import PipelexError, ValidationErrorItem, iter_pipelex_cause_chain
from pipelex.cogt.inference.error_classification import UserAction, UserActionKind
from pipelex.core.exceptions import (
    DryRunFailureErrorData,
    PipeFactoryErrorData,
    PipelexBundleBlueprintValidationErrorData,
    PipesAndConceptValidationErrorData,
)
from pipelex.errors.error_code_declaration import ABSTRACT_ERROR, ErrorCodeDeclaration, ErrorCodeSet, InheritsCause
from pipelex.errors.error_codes import ErrorCode, code_is_method_domain
from pipelex.errors.problem import PipelexProblem, ProblemView, make_location
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.pipe_run.exceptions import find_failure_location
from pipelex.pipe_run.located_failure import failure_location_of, locate_failure_message, located_problem, located_root_fault
from pipelex.pipeline.validation_errors import (
    ConceptSuggestions,
    ValidationItemCode,
    build_validation_error_items,
    problem_item_of,
    validation_item_code,
)
from pipelex.system.pipe_run_mode import PipeRunMode


class PipeExecutionError(PipelexError):
    """A run the runner cannot set up: no pipe to start at, or inputs that do not fit the run's models."""

    error_code = ErrorCodeSet(default=CoreCode.RUNTIME_UNEXPECTED, others=(CoreCode.REQUEST_PIPE_UNSPECIFIED, CoreCode.INPUT_INVALID))


class PipelineExecutionError(PipelexError):
    """Wraps any failure that occurred while running a pipeline, reported as its root fault.

    The runner raises it around every failure that happens once the run's job exists, so a host
    catches one class whatever went wrong. Its ``pipe_code`` and ``pipe_stack`` name the pipe where
    the failure happened and its path from the entry pipe, taken from the innermost location on the
    cause chain (the ``PipeRouterError`` of the pipe that failed). When the failure was never located
    (it happened outside any routed pipe run, or it crossed a transport boundary as a report that
    already names its pipe), ``pipe_code`` is the entry pipe and ``pipe_stack`` is empty.

    Its problem is not its own. It takes its cause's code, and ``to_problem()`` is the root fault's, the first
    ``PipelexError`` on the cause chain that carries a code of its own, or the problem such an error recovered across
    a transport boundary, with a ``location`` naming the failing pipe and its path. See
    ``pipelex.pipe_run.located_failure``.
    """

    error_code = InheritsCause(fallback=CoreCode.RUNTIME_UNEXPECTED)

    def __init__(
        self,
        message: str,
        run_mode: PipeRunMode,
        pipe_code: str,
        output_name: str | None,
        pipe_stack: list[str],
    ):
        self.run_mode = run_mode
        self.pipe_code = pipe_code
        self.output_name = output_name
        self.pipe_stack = list(pipe_stack)  # snapshot: the live stack unwinds after this error is raised
        super().__init__(message)

    @classmethod
    def make_for_run_failure(
        cls,
        *,
        failure: PipelexError,
        run_mode: PipeRunMode,
        entry_pipe_code: str,
        output_name: str | None,
    ) -> Self:
        """Wrap a run's `failure`, located where it happened; the caller raises the result `from failure`.

        The location is the innermost ``PipeRouterError`` on the failure's cause chain, never the
        live pipe stack, which has unwound by the time the runner sees the failure.
        """
        location = find_failure_location(error=failure)
        pipe_code: str
        pipe_stack: list[str]
        if location is None:
            pipe_code = entry_pipe_code
            pipe_stack = []
        else:
            pipe_code = location.pipe_code
            pipe_stack = location.pipe_stack
        return cls(
            message=locate_failure_message(failure=failure, pipe_code=pipe_code, pipe_stack=pipe_stack),
            run_mode=run_mode,
            pipe_code=pipe_code,
            output_name=output_name,
            pipe_stack=pipe_stack,
        )

    @override
    def to_problem(
        self,
        *,
        view: ProblemView,
        request_id: str | None = None,
        pipeline_run_id: str | None = None,
        failure_location: ProblemLocation | None = None,
    ) -> PipelexProblem:
        location = failure_location or failure_location_of(pipe_code=self.pipe_code, pipe_stack=self.pipe_stack)
        root_fault = located_root_fault(wrapper=self)
        if root_fault is None:
            return super().to_problem(view=view, request_id=request_id, pipeline_run_id=pipeline_run_id, failure_location=location)
        return located_problem(
            wrapper=self, root_fault=root_fault, view=view, request_id=request_id, pipeline_run_id=pipeline_run_id, failure_location=location
        )


class PipeStackOverflowError(PipelexError):
    """A run nested pipes deeper than the configured limit, usually a method that recurses."""

    error_code = CoreCode.PIPE_STACK_OVERFLOW

    def __init__(self, message: str, limit: int, pipe_stack: list[str]):
        self.limit = limit
        self.pipe_stack = list(pipe_stack)  # snapshot: the live stack unwinds after this error is raised
        super().__init__(message)

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"limit": self.limit}


class PipeLoopTurnLimitError(PipelexError):
    """A run would go round one loop of its method more times than the runtime's limit for one loop.

    A pipe started while it is already on the run's pipe stack closes a loop, and starts one more turn of it, its turn
    being the number of times it is already on the stack (`PipeRunParams.push_pipe_to_stack`). The turn past
    `PipeRunParams.max_loop_turns`, the deployment's `[interpreter.pipe_run] max_loop_turns` unless the run's host set its
    own, is refused before the pipe starts, naming the loop. The method is valid MTHDS: the limit is the runtime's.

    Attributes:
        pipe_code: The pipe the loop starts and ends at.
        loop: The pipes around the loop, from `pipe_code` back to itself, in the order the run started them.
        turns: The turn the run would have started.
        limit: The most turns the run may take round one loop.
    """

    error_code = PipelexErrorCode.DEPLOYMENT_LOOP_TURN_LIMIT_EXCEEDED

    def __init__(self, message: str, *, pipe_code: str, loop: list[str], turns: int, limit: int):
        self.pipe_code = pipe_code
        self.loop = list(loop)
        self.turns = turns
        self.limit = limit
        super().__init__(message)

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"pipe": self.pipe_code, "loop": self.loop, "turns": self.turns, "limit": self.limit}


class PipeRunBudgetError(PipelexError):
    """A run would start more pipe runs in all than the runtime's budget for one run.

    The stack limit bounds how deeply pipe runs nest; this budget bounds how many one run starts, which a controller whose
    steps or branches each run the level below again multiplies with each level. Every pipe run adds one to its run's
    tally (`pipelex.pipe_run.pipe_run_budget`), and the one that would pass `[interpreter.pipe_run] max_pipe_runs` is
    refused before it starts. The method is valid MTHDS: the budget is the runtime's, so the refusal carries
    `pipelex.deployment.pipe_run_budget_exceeded`.

    Attributes:
        pipe_code: The pipe whose run would have passed the budget.
        budget: The most pipe runs this runtime starts for one run.
    """

    error_code = PipelexErrorCode.DEPLOYMENT_PIPE_RUN_BUDGET_EXCEEDED

    def __init__(self, message: str, *, pipe_code: str, budget: int):
        self.pipe_code = pipe_code
        self.budget = budget
        super().__init__(message)

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"pipe": self.pipe_code, "budget": self.budget}


class ValidationDeadlineError(PipelexError):
    """The dry runs of one in-process validation ran past the runtime's deadline, and were stopped.

    A validation dry-runs every pipe of the method on mock inputs, and once more to draw its graph. A dry run calls no
    model, but a method whose every level runs the level below several times makes its dry runs start many pipe runs, on
    the event loop of the process that validates it. The dry runs of one validation stop at
    `[interpreter.method_limits] max_validation_dry_run_seconds` (`pipelex.pipeline.validation_deadline`), and the
    validation is refused with `pipelex.deployment.validation_deadline_exceeded`. A run has no such deadline.

    Attributes:
        limit_seconds: The most time this runtime gives one validation's dry runs, or their pattern searches when those spent theirs.
    """

    error_code = PipelexErrorCode.DEPLOYMENT_VALIDATION_DEADLINE_EXCEEDED

    def __init__(self, message: str, *, limit_seconds: float):
        self.limit_seconds = limit_seconds
        super().__init__(message)

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"limit": self.limit_seconds}


class PipelineManagerNotFoundError(PipelexError):
    """The pipeline manager holds no run under an id it was asked for: an internal lookup of ours."""

    error_code = CoreCode.RUNTIME_UNEXPECTED


class PipelineManagerAlreadyExistsError(PipelexError):
    """A run id the caller supplied is still in flight; the next step is to pick another id."""

    error_code = PipelexErrorCode.RUN_ALREADY_EXISTS


def _summarize_bundle_validation_message(
    *,
    blueprint_errors: list[PipelexBundleBlueprintValidationErrorData],
    factory_errors: list[PipeFactoryErrorData],
    pipe_validation_errors: list[PipesAndConceptValidationErrorData],
    dry_run_failures: list[DryRunFailureErrorData],
    raw_message: str,
) -> str:
    """Compose a clean, author-facing top-line summary of a bundle-validation failure (disease C).

    The pydantic / interpreter path builds ``raw_message`` by ``str()``-ing a pydantic
    ``ValidationError``, leaking a ``Validation error(s): … Value errors: '<field>': Value error, …``
    dump (and prefixes like ``Pipe validation failed:`` / ``Could not load MTHDS bundle from '…'
    because of:``) into every surface that shows the top-line — the agent JSON ``message`` and the
    API report ``message`` / ``detail``. The per-error item messages are already clean and
    author-facing, so summarize from them instead of the raw pydantic string: the lone item
    message when there is one categorized error, or ``N validation errors (first: …)`` when there
    are several.

    Falls back to ``raw_message`` only when there is no categorized data at all — a parse-level
    failure (TOML syntax, an empty blueprint, a bundle elaborator) whose raw message is the
    authoritative description and the sole diagnostic. Reads only the ``message`` field off each
    error-data model — no fix planning — so it is cheap enough to run in ``__init__``. Ordering
    mirrors ``build_validation_error_items`` (blueprint → factory → pipe/concept → dry run) so the
    "first" message is the same item the structured surfaces list first.
    """
    item_messages = [error.message for error in blueprint_errors]
    item_messages += [error.message for error in factory_errors]
    item_messages += [error.message for error in pipe_validation_errors]
    item_messages += [failure.message for failure in dry_run_failures]
    if not item_messages:
        return raw_message
    first_message = item_messages[0]
    if len(item_messages) == 1:
        return first_message
    return f"{len(item_messages)} validation errors (first: {first_message})"


# The error-data models that carry a ``source`` beside their ``message``.
_SourcedErrorData = TypeVar(
    "_SourcedErrorData", PipelexBundleBlueprintValidationErrorData, PipesAndConceptValidationErrorData, DryRunFailureErrorData
)

# A withheld name counts only standing on its own: not preceded by a character that could continue a path, a URI
# or an identifier, and not followed by one. So a host file spelled ``notices.mthds`` is not found inside the
# caller's ``api://notices.mthds`` or a dependency's ``tide_notices.mthds``.
_NAME_START_GUARD = r"(?<![\w.\-/\\:])"
_NAME_END_GUARD = r"(?![\w.\-/\\])"


class _FileWithholding(NamedTuple):
    """The names a verdict must not carry, and what a message reads in their place."""

    names: frozenset[str]
    pattern: re.Pattern[str]
    placeholder: str

    @classmethod
    def make_from_names(cls, *, names: Collection[str], placeholder: str) -> "_FileWithholding":
        if not names:
            # Nothing to withhold: a pattern that never matches, where an empty alternation would match everywhere.
            return cls(names=frozenset(), pattern=re.compile(r"(?!)"), placeholder=placeholder)
        # Longest first, so a name that extends another is replaced whole.
        alternatives = "|".join(re.escape(name) for name in sorted(set(names), key=len, reverse=True))
        pattern = re.compile(f"{_NAME_START_GUARD}(?:{alternatives}){_NAME_END_GUARD}")
        return cls(names=frozenset(names), pattern=pattern, placeholder=placeholder)

    def withheld_text(self, *, text: str) -> str:
        return self.pattern.sub(lambda _match: self.placeholder, text)

    def withheld_errors(self, *, errors: list[_SourcedErrorData]) -> list[_SourcedErrorData]:
        """The error data without a withheld name as its ``source``, its ``field_path``, in its ``message`` or its ``params``.

        A pipe-validation error located from the pipe-source map carries its file as its ``field_path`` too
        (``categorize_pipe_validation_with_libraries_error``), so a withheld file leaves that field empty. A dry-run
        failure's parameters render its item's sentence, so a text among them, such as the template file a host's step
        names, reads the placeholder too.
        """
        withheld: list[_SourcedErrorData] = []
        for error in self._without_withheld_restatements(errors=errors):
            update: dict[str, Any] = {
                "source": None if error.source in self.names else error.source,
                "message": self.withheld_text(text=error.message),
            }
            if isinstance(error, PipesAndConceptValidationErrorData) and error.field_path in self.names:
                update["field_path"] = ""
            if error.params:
                update["params"] = self.withheld_params(params=error.params)
            withheld.append(error.model_copy(update=update))
        return withheld

    def _without_withheld_restatements(self, *, errors: list[_SourcedErrorData]) -> list[_SourcedErrorData]:
        """The errors without those located in a withheld file that restate a name conflict another error locates elsewhere.

        A name declared twice is one error per file declaring it (``duplicate_ref_items``). When one of those files is
        withheld, its error would be located nowhere and name the other declaration, which the error located in the
        caller's own file already names: the caller reads that one alone.
        """
        located_conflicts = {
            conflict_name for error in errors if error.source not in self.names and (conflict_name := _duplicate_declaration_name(error=error))
        }
        return [error for error in errors if error.source not in self.names or _duplicate_declaration_name(error=error) not in located_conflicts]

    def withheld_params(self, *, params: dict[str, Any]) -> dict[str, Any]:
        """Parameters reading the placeholder where a text of them named a withheld file."""
        return {name: self._withheld_value(value=value) for name, value in params.items()}

    def withheld_item(self, *, item: ProblemItem) -> ProblemItem:
        """A problem item reading the placeholder where a text of it, its sentence, a parameter or a locator, named a withheld file."""
        return ProblemItem.model_validate(self._withheld_value(value=item.as_wire()))

    def _withheld_value(self, *, value: Any) -> Any:
        """A value reading the placeholder where a text of it, at any depth, named a withheld file."""
        if isinstance(value, str):
            return self.withheld_text(text=value)
        if isinstance(value, list):
            return [self._withheld_value(value=item) for item in cast("list[Any]", value)]
        if isinstance(value, dict):
            return {key: self._withheld_value(value=item) for key, item in cast("dict[str, Any]", value).items()}
        return value


def _duplicate_declaration_name(*, error: _SourcedErrorData) -> str | None:
    """The name an error reports declared twice, when it is a ``method.name_conflict`` of a duplicate declaration."""
    if not error.params:
        return None
    match error.params.get("conflict"):
        case MethodNameConflictConflict.DUPLICATE_DECLARATION:
            name = error.params.get("name")
            return name if isinstance(name, str) else None
        case _:
            return None


def withhold_names_in_text(*, text: str, names: Collection[str], placeholder: str) -> str:
    """``text`` reading ``placeholder`` where it named one of ``names`` standing on its own, never inside a longer name.

    The rule a verdict's messages are withheld by (:meth:`ValidateBundleError.withholding_files`), for a channel that
    is not a verdict's error data, such as an advisory warning.
    """
    return _FileWithholding.make_from_names(names=names, placeholder=placeholder).withheld_text(text=text)


# The code of a verdict itself, which no item of it takes: its sentence says nothing of any one fault.
_VERDICT_UMBRELLA_CODES: frozenset[ErrorCode] = frozenset({CoreCode.METHOD_INVALID})


class ValidateBundleError(PipelexError):
    """Raised when a bundle is refused while it is loaded or validated: the invalid verdict, carrying one
    structured item per refusal in ``validation_errors``. Every refusal of the bundle itself becomes one —
    every parser error, categorized or not, the factory and pipe-validation errors, one ``dry_run`` item
    per pipe whose dry run failed, an unknown model (``unknown_model``) and any other refusal of the
    caller's input — each keeping the locators its raise site had, such as a TOML syntax error's ``line``
    and ``column`` and an unresolved concept's ``declared_concepts``, while a failure of the tool or its
    environment propagates as a no-verdict fault instead. A run raises it too, when the bundle it was given
    is refused while it loads, before any pipe runs: the same verdict, with the same items, that validating
    the bundle gives.

    This error aggregates validation errors from different stages:
    - Blueprint validation errors (from interpreter)
    - Pipe factory errors (from PipeFactoryError exceptions, e.g., missing concepts)
    - Pipe validation errors (from PipeValidationError exceptions)
    - Pipe/Concept instantiation errors (from Pydantic ValidationError during factory instantiation)
    - Dry run failures (one per failing pipe, each projected as its own ``dry_run`` item)

    Signatures are **never** an error (D-B): an unimplemented ``PipeSignature`` reached during
    validation is a runnability fact (reported library-wide via the report's ``pending_signatures``
    + ``is_runnable``), not a validation failure — so this error no longer carries a signature channel.

    All errors are categorized and stored in their respective lists.

    Its code is ``method.invalid``, each item keeping its own code on the problem's ``errors``; a request that names
    nothing to validate, such as an empty set of bundle contents, is ``request.invalid``, chosen at its raise site.
    The validation translation builds one only when at least one item is the method's
    (``pipelex.pipeline.validate_bundle_translation``): a refusal whose every item is a fault of another actor answers
    that fault, never an invalid verdict.
    """

    error_code = ErrorCodeSet(default=CoreCode.METHOD_INVALID, others=(CoreCode.REQUEST_INVALID,))
    user_action = UserAction(
        kind=UserActionKind.CHANGE_INPUT,
        # The next step points at the items' own: each item says what is wrong and where, and carries a
        # suggested fix when one can be derived, so the top level says to follow them rather than to go read them.
        detail="Edit the bundle as each validation error says: apply its suggested fix where it has one, after confirming an unsafe one",
    )

    def __init__(
        self,
        message: str,
        pipelex_bundle_blueprint_validation_errors: list[PipelexBundleBlueprintValidationErrorData] | None = None,
        pipe_factory_errors: list[PipeFactoryErrorData] | None = None,
        pipe_validation_errors: list[PipesAndConceptValidationErrorData] | None = None,
        pipe_concept_instantiation_errors: list[PipesAndConceptValidationErrorData] | None = None,
        dry_run_failures: list[DryRunFailureErrorData] | None = None,
    ):
        self.pipelex_bundle_blueprint_validation_errors = pipelex_bundle_blueprint_validation_errors or []
        self.pipe_factory_errors = pipe_factory_errors or []
        self.pipe_validation_errors = pipe_validation_errors or []

        # Pipe/Concept instantiation errors from Pydantic ValidationError during factory instantiation
        # TODO: Currently not caught, but structure is prepared for future implementation
        self.pipe_concept_instantiation_errors = pipe_concept_instantiation_errors or []

        # One located failure per pipe whose dry run failed (see ``BundleValidator``).
        self.dry_run_failures = dry_run_failures or []

        # The files a withheld verdict must not name (``withholding_files``), withheld again from every problem item it
        # builds, since an item reads parameters from beyond the verdict's own channels, its cause's among them.
        self._file_withholding: _FileWithholding | None = None

        # Disease C: the top-line ``message`` is often a leaky ``str(pydantic ValidationError)``
        # (``Value errors: '<field>': Value error, …``). Replace it at the source with a clean
        # summary derived from the already-clean per-error item messages, so every surface that
        # shows the top-line benefits (one engine), not just the CLI markdown. The raw ``message``
        # still rides the ``fallback_message`` residual, which only fires when there is no categorized
        # data (the summary is the raw message in that same case, so the two stay consistent).
        super().__init__(
            _summarize_bundle_validation_message(
                blueprint_errors=self.pipelex_bundle_blueprint_validation_errors,
                factory_errors=self.pipe_factory_errors,
                pipe_validation_errors=self.pipe_validation_error_data,
                dry_run_failures=self.dry_run_failures,
                raw_message=message,
            )
        )

    def withholding_files(self, *, withheld_files: Collection[str], placeholder: str) -> "ValidateBundleError":
        """This verdict with the given files taken out of every channel that could name them.

        An item whose ``source`` is one of ``withheld_files`` carries no ``source``, an item whose ``field_path``
        is one carries none either, and every message, the
        items' and the verdict's own, reads ``placeholder`` where it named one of them standing on its own,
        never inside a longer name. An item of a withheld file restating a name conflict an item located elsewhere
        reports is left out, as it would be located nowhere. Everything else is kept, the items' locators included, so it
        is the same answer about the same bundle. Every channel the constructor takes is carried here: a channel added to
        it must be added here too, which ``test_validate_bundle_error_withholding`` pins. So is what the raise site chose
        after building it: the code it chose (:meth:`with_error_code`), and the parameters and items it gave
        (:meth:`with_params`, :meth:`with_items`), withheld as the messages are. The new verdict keeps the withholding,
        and every problem item it builds (:meth:`problem_items`) is withheld too, its sentence, every parameter and its
        locators: an item no stage classified takes the parameters of the refusal the verdict was built from, its
        cause, which the withholding never rewrote. A validator of submitted content uses it to keep the files of the
        host's own library directories, paths on the host, out of a verdict the caller reads.

        Args:
            withheld_files: Every spelling of every file the verdict must not name.
            placeholder: What a message reads where it named one of them.

        Returns:
            A new verdict; this one is left as it is.
        """
        withholding = _FileWithholding.make_from_names(names=withheld_files, placeholder=placeholder)
        withheld = ValidateBundleError(
            message=withholding.withheld_text(text=self.message),
            pipelex_bundle_blueprint_validation_errors=withholding.withheld_errors(errors=self.pipelex_bundle_blueprint_validation_errors),
            pipe_factory_errors=[
                error.model_copy(update={"message": withholding.withheld_text(text=error.message)}) for error in self.pipe_factory_errors
            ],
            pipe_validation_errors=withholding.withheld_errors(errors=self.pipe_validation_errors),
            pipe_concept_instantiation_errors=withholding.withheld_errors(errors=self.pipe_concept_instantiation_errors),
            dry_run_failures=withholding.withheld_errors(errors=self.dry_run_failures),
        )
        if self._chosen_error_code is not None:
            withheld.with_error_code(self._chosen_error_code)
        if self.given_params:
            withheld.with_params(**withholding.withheld_params(params=self.given_params))
        if self._given_items:
            withheld.with_items(items=[withholding.withheld_item(item=item) for item in self._given_items])
        withheld._file_withholding = withholding
        return withheld

    @property
    def pipe_validation_error_data(self) -> list[PipesAndConceptValidationErrorData]:
        """Backwards compatibility: combine pipe validation and instantiation errors.

        This property provides the old interface for accessing all pipe/concept validation errors.
        """
        # TODO: refactor so we don't need this anymore?
        return self.pipe_validation_errors + self.pipe_concept_instantiation_errors

    def validation_error_items(self) -> list[ValidationErrorItem]:
        """Project every channel this verdict carries into typed wire items, via the shared builder.

        The one projection behind the problem's items (:meth:`problem_items`), the ``/validate`` verdict, the agent
        CLI's ``validation_errors`` array and ``pipelex fix``, so no surface can drop a channel another
        keeps. The pipe-validation arm uses :attr:`pipe_validation_error_data` (pipe validation
        **plus** pipe/concept instantiation errors) so the instantiation category is not silently
        dropped. Each dry-run failure becomes its own located ``dry_run`` item. Finally
        ``fallback_message=self.message`` is passed so a parse-level failure (TOML syntax, an empty
        blueprint, a bundle elaborator) — which carries only a message — still surfaces one
        ``blueprint_validation`` residual item. Together these make the structured-info invariant
        **total**: an invalid verdict never rides a bare ``detail`` with an empty
        ``validation_errors[]``.
        """
        return build_validation_error_items(
            blueprint_errors=self.pipelex_bundle_blueprint_validation_errors,
            factory_errors=self.pipe_factory_errors,
            pipe_validation_errors=self.pipe_validation_error_data,
            dry_run_failures=self.dry_run_failures,
            fallback_message=self.message,
        )

    @override
    def problem_items(self) -> list[ProblemItem] | None:
        """One problem item per validation item, each with its own code (:meth:`item_codes`).

        On a withheld verdict (:meth:`withholding_files`), every item is withheld whole, its sentence, its parameters and
        its locators, whichever channel each came from.
        """
        concept_suggestions = ConceptSuggestions()
        items = [
            problem_item_of(item=item, code=item_code.code, params=item_code.params, concept_suggestions=concept_suggestions)
            for item, item_code in self._coded_items()
        ]
        if self._file_withholding is not None:
            file_withholding = self._file_withholding
            items = [file_withholding.withheld_item(item=item) for item in items]
        return items or None

    def item_codes(self) -> list[ValidationItemCode]:
        """The code of each of :meth:`validation_error_items`, in its order (:meth:`problem_items`'s codes)."""
        return [item_code for _, item_code in self._coded_items()]

    def _coded_items(self) -> list[tuple[ValidationErrorItem, ValidationItemCode]]:
        """Each of :meth:`validation_error_items` with its code: a dry run's the failure's, any other its type's.

        An item no stage classified takes the code of the refusal this verdict was built from when that refusal is
        the method's, and ``method.schema_violation`` otherwise. A refusal under ``method.invalid``, the verdict's own
        umbrella, whose sentence says nothing of the item, is read through to the error it was raised from: a library
        that could not load a bundle forwards the parser's refusal of its syntax that way.
        """
        residual_code: ErrorCode = CoreCode.METHOD_SCHEMA_VIOLATION
        # The parameters the refusal's code renders from, as a caller reads them, which an item taking its code keeps.
        residual_params: dict[str, Any] | None = None
        cause = self.__cause__
        for refusal in iter_pipelex_cause_chain(cause) if cause is not None else ():
            refusal_code = refusal.resolve_error_code()
            if refusal_code in _VERDICT_UMBRELLA_CODES:
                continue
            if code_is_method_domain(code=refusal_code):
                residual_code = refusal_code
                residual_params = refusal.caller_params() or None
            break
        dry_run_failures = iter(self.dry_run_failures)
        coded_items: list[tuple[ValidationErrorItem, ValidationItemCode]] = []
        for item in self.validation_error_items():
            item_code: ErrorCode
            item_params: dict[str, Any] | None = None
            if item.category.is_dry_run:
                dry_run_failure = next(dry_run_failures, None)
                item_code = dry_run_failure.code if dry_run_failure is not None else CoreCode.RUNTIME_UNEXPECTED
                item_params = dry_run_failure.params if dry_run_failure is not None else None
            elif item.error_type is None:
                item_code = residual_code
                item_params = residual_params
            else:
                item_code = validation_item_code(item=item, residual_code=residual_code)
            coded_items.append((item, ValidationItemCode(code=item_code, params=item_params)))
        return coded_items


class TreePythonSyntaxError(PipelexError):
    """A Python file of a method's tree that is not UTF-8 text or does not parse, found when the tree is validated.

    It is the cause of the invalid verdict the validation raises, one item per such file, so each item takes its code,
    ``method.syntax``, with its own ``finding``; the error's own parameters describe the first file.
    """

    error_code = CoreCode.METHOD_SYNTAX


class ManifestPresentationError(PipelexError):
    """A manifest's `result_line` or `examples` breaks a rule only a runtime holding the method can apply.

    `method.package_invalid` with the `ManifestPackageReason` the format names (`result_line_invalid`, or
    `example_invalid` with the example file's path), or `method.resource_missing` for an example naming no file of the
    method's tree. Raised where a method is validated, it becomes the verdict's item.
    """

    error_code = ErrorCodeSet(default=CoreCode.METHOD_PACKAGE_INVALID, others=(CoreCode.METHOD_RESOURCE_MISSING,))


class HostLibraryLoadRefusalError(PipelexError):
    """A method of this host's own library directories refused to load: the deployment's fault, never the caller's input.

    A server loads its library directories beside a request's bundles (`library_dirs_are_callers` False), and they are
    the deployment's, so a pipe there that its factory refuses, that names a model the deck does not define, or that
    refuses in any other way the caller's own content would be refused, is the deployment's configuration failing to
    validate: `pipelex.config.invalid`, the code the registry gives the libraries among the runtime's own
    configuration, and the one `HostLibraryTreeError` and `HostLibraryRequirementsError` carry for the same
    directories. Its message names the method's refusal, which only the operator reads, and the caller reads the
    code's sentence, which quotes none of the host library's text. It is deliberately no `LibraryError`, which a
    validation would report as the caller's invalid bundle.
    """

    error_code = PipelexErrorCode.CONFIG_INVALID


class PipeIOContractError(PipelexError):
    """Raised when projecting a validated pipe into its `pipe_io_contracts` IO contract fails.

    Wraps a JSON-Schema rendering failure (a pydantic schema-generation error on a
    structure class) into a structured Pipelex error, so every validate surface —
    direct and Temporal alike — reports it identically instead of leaking a raw
    third-party exception (which the Temporal error boundary would not convert and
    Temporal would pointlessly retry).
    """

    error_code = CoreCode.METHOD_CONCEPT_INVALID


# The finding of `method.concept_invalid` for a concept whose structure has no JSON Schema: what the caller can act on,
# where the operator's message names the schema generator's own error.
SCHEMA_UNRENDERABLE_FINDING = "its structure cannot be described as a JSON Schema"


class PipelineInputContentError(PipelexError):
    """A pipeline input's content reference (url) is unusable.

    Raised by the input normalizer when an Image/Document input carries a local
    path that cannot be read, or a pipelex-storage:// reference the storage
    provider refuses as a key (a path escaping local storage, for one). The
    caller supplied the value — INPUT domain, so API servers answer 422, never
    a sanitized 500 (a blank url used to surface as IsADirectoryError('.') → 500).

    The message names the resolved path and the ``OSError`` subclass that
    rejected it, or the storage provider's reason for refusing a key, which are
    server-side storage facts: it rides only the operator's diagnostics, since a
    caller reading it could probe the runner's filesystem — ``PermissionError``
    on a path that exists reads differently from ``FileNotFoundError`` on one
    that does not. The caller reads the code's sentence.

    It takes its cause's code, so a storage key refused as a traversal reports the storage error's own code,
    and a key refused for another reason the fallback, a malformed storage address. A raise site that knows
    better chooses: a reference to nothing stored (``input.reference_not_found``), a data URL or a local
    file that cannot be read (``input.file_unreadable``).
    """

    error_code: ClassVar[ErrorCodeDeclaration] = InheritsCause(
        fallback=PipelexErrorCode.STORAGE_URI_INVALID,
        others=(CoreCode.INPUT_REFERENCE_NOT_FOUND, CoreCode.INPUT_FILE_UNREADABLE),
    )
    user_action = UserAction(
        kind=UserActionKind.CHANGE_INPUT,
        detail=(
            "Provide a valid url on every Image/Document input (https://, data:, pipelex-storage://, or an existing local file when running locally)."
        ),
    )

    def __init__(self, message: str, *, input_name: str | None = None, field: str | None = None):
        """The refusal of a file input, named by the run input it belongs to and the path down to it.

        Args:
            message: The operator's diagnostics.
            input_name: The run input the file belongs to, the root of its path: `documents`. It is the problem's
                `input` and `location.input`.
            field: The dotted path from that input down to what is refused, the input included: `documents[1]`, or
                `documents[1].url` for its url. It is `location.field`, and the `field` of a code that declares one.
        """
        super().__init__(message)
        self.input_name = input_name
        self.field = field

    @override
    def problem_params(self) -> dict[str, Any]:
        params: dict[str, Any] = {}
        if self.input_name is not None:
            params["input"] = self.input_name
        if self.field is not None:
            params["field"] = self.field
        return params

    @override
    def problem_location(self) -> ProblemLocation | None:
        return make_location(input_name=self.input_name, field=self.field)


class PipelineInputUrlInvalidError(PipelineInputContentError):
    """An Image/Document input carries an http(s) url that does not parse as one.

    The message repeats the url the caller supplied and what is wrong with its
    shape, both of which are the caller's own facts. Whether
    the resource behind a well-formed url exists is not decided here — the operator
    that consumes the input fetches it and reports a real failure.
    """

    error_code = CoreCode.INPUT_INVALID
    user_action = UserAction(
        kind=UserActionKind.CHANGE_INPUT,
        detail="Provide a well-formed http(s) URL: a scheme, a host, and no whitespace.",
    )


class PipelineInputFormatError(PipelineInputContentError):
    """A file input's format is one its input slot, or the pipe that consumes it, cannot take.

    Raised at run setup, after the setup established each file input's format from its bytes, so the
    run is refused before any pipe spends anything on it. A message in this family carries only facts the
    caller supplied (the input's path in the inputs, the file's identified type) or the method declares (a
    pipe, a model, the formats that model reads), never a url, a storage key or a server-side reason.
    """

    error_code: ClassVar[ErrorCodeDeclaration] = ABSTRACT_ERROR
    user_action = UserAction(
        kind=UserActionKind.CHANGE_INPUT,
        detail="Give the input a file in a format the method can read.",
    )


class PipelineInputNotAnImageError(PipelineInputFormatError):
    """An Image input holds a file whose bytes identify it as something other than an image.

    Refused whatever will consume it: an Image holding a PDF is wrong for every consumer, so the check
    needs no model. It fires only on a positive identification, so an image the sniffer cannot
    identify, an SVG for one, is left to its consumer.
    """

    error_code = CoreCode.INPUT_FILE_TYPE_UNSUPPORTED

    user_action = UserAction(
        kind=UserActionKind.CHANGE_INPUT,
        detail="Give an image file, such as PNG, JPEG or WebP, to every Image input.",
    )


class PipelineInputFileFormatError(PipelineInputFormatError):
    """A file input, once its bytes were read, is in none of the formats its site's `file_formats` list.

    `input.invalid`, its `field` the dotted path from the input to the file's `mime_type`: `mime_type` when the input is the
    file, an item of a plural input included, and `contract.mime_type` for a file a structured input holds in its
    `contract` field. The type judged is the one the read decides, the caller's declaration only when the read gives none,
    and a file whose type is still unknown is in none of the formats (spec: mthds-format.md, "File Formats"). The message
    names the type found and the formats the site takes, which the caller supplied and the method declares.
    """

    error_code = CoreCode.INPUT_INVALID

    user_action = UserAction(
        kind=UserActionKind.CHANGE_INPUT,
        detail="Give the input a file in one of the formats the method lists for it.",
    )


class PipeReceivedFileFormatError(PipelexError):
    """A step's input slot receives a file an earlier step of the method produced, in none of the formats the slot takes.

    `pipe.output_invalid`: the file is not the caller's, so changing the run's inputs cannot fix it; the method's steps
    disagree on the file's format, the one producing it writing a format the one receiving it does not take. `pipe` is the
    receiving step, which found the disagreement, `output_concept` the concept the file was produced as, and `fields` the
    dotted path to the file's `mime_type` within the slot's value. A file the caller gave is refused as `input.invalid`
    instead (`PipelineInputFileFormatError`).
    """

    error_code = CoreCode.PIPE_OUTPUT_INVALID

    def __init__(self, message: str, *, pipe_code: str, output_concept: str, fields: list[str]):
        self.pipe_code = pipe_code
        self.output_concept = output_concept
        self.fields = fields
        super().__init__(message)

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"pipe": self.pipe_code, "output_concept": self.output_concept, "fields": self.fields}


class PipelineInputNotAnAudioError(PipelineInputFormatError):
    """An Audio input holds a file whose bytes identify it as something other than a recording.

    Refused whatever will consume it, as an Image holding a PDF is: no consumer of an Audio reads a PDF or an
    image. It fires only on a positive identification, so a recording the sniffers cannot identify, a file
    whose bytes carry no signature such as plain text, and a type the caller merely declared, are left to
    their consumer.
    """

    error_code = CoreCode.INPUT_FILE_TYPE_UNSUPPORTED

    user_action = UserAction(
        kind=UserActionKind.CHANGE_INPUT,
        detail="Give a recording, such as WAV, MP3, M4A or FLAC, to every Audio input.",
    )


class PipelineInputFormatUnsupportedError(PipelineInputFormatError):
    """A file input is certain to reach a pipe that cannot take it.

    Raised at run setup by the pre-run consumer check, which walks the entry pipe to find the
    operators each input reaches. It refuses only a consumer that is certain to run, reached through
    no condition and no liftable step, whose model does not read the file's known format, or that
    asks for page views of a file that is not a PDF. One error lists every violation, each naming the
    input, the format and the pipe, and for a model that does not read the file, the model and the
    formats it reads.
    """

    error_code = CoreCode.INPUT_FILE_TYPE_UNSUPPORTED

    user_action = UserAction(
        kind=UserActionKind.CHANGE_INPUT,
        detail="Give each file input in a format the pipe that consumes it can take.",
    )


class FileInputWalkBudgetError(PipelexError):
    """Finding which steps read a run's file inputs would visit more pipes than the runtime's budget for one run.

    Run setup walks the entry pipe to find the steps that will read each file input (`pipelex.pipeline.file_input_consumers`),
    visiting a pipe reached again with the same tracked inputs once. A method whose shared steps are called with different
    inputs at every level still makes the walk grow at every level, so the walk counts its visits against
    `[interpreter.method_limits] max_file_input_walk_visits` and refuses the method past it: at a run's setup, before
    any input is stored, and in a validation's dry run of each pipe whose inputs may hold a file, since the walk depends
    on the method alone. It is the runtime's limit, so the refusal carries
    `pipelex.deployment.file_input_walk_budget_exceeded`.

    Attributes:
        pipe_ref: The pipe the run starts from.
        budget: The most pipes this runtime visits for one run.
    """

    error_code = PipelexErrorCode.DEPLOYMENT_FILE_INPUT_WALK_BUDGET_EXCEEDED

    def __init__(self, message: str, *, pipe_ref: str, budget: int):
        self.pipe_ref = pipe_ref
        self.budget = budget
        super().__init__(message)

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"pipe_ref": self.pipe_ref, "budget": self.budget}


class PipelineInputUrlMissingError(PipelineInputContentError):
    """An Image/Document input carries a blank url."""

    error_code = CoreCode.INPUT_INVALID


class MethodEntryError(PipelexError):
    """Raised when a method has no single pipe to start at, or no single bundle defining the pipe named.

    The rule is the MTHDS protocol's for a run that names no `pipe_code`, and every command acting on one pipe of a
    method's folder applies it to settle that pipe, `run`, `inputs` and `build` among them: the manifest's `main_pipe`,
    in a domain exporting it, when the method's tree holds a `METHODS.toml` at its root, or, in a method with no manifest,
    the one `main_pipe` its bundles declare. A manifest declaring none, or one that names no single pipe so, and a method
    with no manifest whose bundles declare none or several, are refused, with the bundles named by their tree paths. So is
    a pipe named for a command that acts on the bundle defining it, when no single bundle of the method defines that pipe.
    A command judging the whole method, such as `validate`, needs no pipe to start at and is not refused. The method is
    the caller's own, so the message is theirs to read.

    Its code defaults to ``request.pipe_unspecified``, a run naming no pipe of a method whose manifest declares no
    ``main_pipe`` or which has no manifest and whose bundles declare none or several: its candidates are every pipe the
    bundles declare, or, where the bundles declare several ``main_pipe``s and no manifest decides, those. The raise site
    chooses ``request.pipe_not_found`` when no bundle of the method defines the pipe the caller named,
    ``request.pipe_ambiguous`` when the caller named a pipe by a bare code that bundles of several domains define,
    ``method.pipe_unresolved`` when no bundle of a domain exporting it defines the pipe the manifest names,
    ``method.ref_ambiguous`` when bundles of several domains exporting it do, ``method.package_invalid``
    when the manifest cannot be read, ``method.syntax`` when a bundle is not text, and ``method.invalid`` when
    the method holds no bundle at all.
    """

    error_code = ErrorCodeSet(
        default=CoreCode.REQUEST_PIPE_UNSPECIFIED,
        others=(
            CoreCode.METHOD_REF_AMBIGUOUS,
            CoreCode.REQUEST_PIPE_AMBIGUOUS,
            CoreCode.REQUEST_PIPE_NOT_FOUND,
            CoreCode.METHOD_PIPE_UNRESOLVED,
            CoreCode.METHOD_PACKAGE_INVALID,
            CoreCode.METHOD_SYNTAX,
            CoreCode.METHOD_INVALID,
        ),
    )
    user_action = UserAction(
        kind=UserActionKind.CHANGE_INPUT,
        detail="Name the pipe, or declare the method's one main_pipe: in its METHODS.toml, or, when it has none, in one of its bundles",
    )
