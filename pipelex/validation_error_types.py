"""The closed registry of ``error_type`` values a bundle-validation diagnostic can carry.

Every ``ValidationErrorItem`` — the per-error wire item behind the agent CLI's
``validation_errors[]`` array and the API's ``/validate`` verdict — names the fault it reports
in an ``error_type`` field. This module is where that vocabulary is defined, in full, and
:data:`VALIDATION_ERROR_TYPES` is the enumeration of it: a consumer that wants to know which
faults the language surface can report reads this registry rather than collecting strings from
whatever diagnostics it happens to have seen.

The registry is a **union of the enums the runtime already raises**, never a second list beside
them. ``PipeValidationErrorType`` and ``PipeFactoryErrorType`` are the two vocabularies the
validation stages produce, :class:`ValidationResidualErrorType` names the one residual channel
that has no stage enum of its own, :class:`HintLintErrorType` carries the intent-hint lints, and
:class:`TemplateCheckErrorType` the warnings a template check finds during a dry run, and
:class:`ValidationCoverageErrorType` the warnings about what a validation's dry runs covered.
Deriving the registry from them is what stops it from drifting: a member added to any of them is
in the registry the moment it is declared, with nothing here to remember to update.

**Two spellings live in one vocabulary, deliberately.** The stage enums are snake_case codes
(``missing_input_variable``), while the dry-run residual is ``DryRunError`` — the name of the
exception that produced it, because that residual is raised as an error object rather than
classified into a code. Normalizing the residual would be a wire break across every consumer
that pins it, and it buys nothing: a reader consuming this registry gets the closed set either
way, and the corpus tag vocabulary already normalizes registry codes to snake_case on the way
in (``DryRunError`` → ``error.dry_run_error``, exactly as ``YesNo`` → ``native.yes_no``).

This module is deliberately low-level — stdlib only, and no ``pipelex`` imports at all — for the
same reason ``pipelex.suggested_fix`` is: ``pipelex.base_exceptions``, where
``ValidationErrorItem`` lives, types its ``error_type`` field against :data:`ValidationErrorType`
and must be able to import it without an import cycle. The stage enums live here rather than
beside the exceptions that raise them precisely so that typing is possible; the exception classes
in ``pipelex.core.pipes.exceptions`` import them back.
"""

from enum import StrEnum
from typing import TypeAlias


class PipeValidationErrorType(StrEnum):
    """Types of pipe validation errors.

    These error types are raised during pipe validation from Pipe/Concept classes.
    """

    MISSING_INPUT_VARIABLE = "missing_input_variable"
    EXTRANEOUS_INPUT_VARIABLE = "extraneous_input_variable"
    INPUT_STUFF_SPEC_MISMATCH = "input_stuff_spec_mismatch"
    INADEQUATE_OUTPUT_CONCEPT = "inadequate_output_concept"
    INADEQUATE_OUTPUT_MULTIPLICITY = "inadequate_output_multiplicity"

    LLM_OUTPUT_CANNOT_BE_IMAGE = "llm_output_cannot_be_image"
    # A PipeLLM or a PipeStructure whose model setting the model it resolves to refuses for the output it
    # generates: a reasoning setting the model's thinking mode refuses, a reasoning budget where it takes only
    # an effort, a thinking budget its max_tokens cannot hold, or a structured output its worker cannot
    # generate. Detected when the pipe is validated against the library, by the request check the model's
    # worker runs before every call, so a run never starts only to fail at its first call.
    LLM_SETTING_REFUSED_BY_MODEL = "llm_setting_refused_by_model"
    INVALID_PIPE_CODE_SYNTAX = "invalid_pipe_code_syntax"
    # An input name that is not a plain snake_case identifier, a dotted name (`invoice.total`) included,
    # on any pipe's `inputs` or as a PipeBatch's `input_list_name`; a stored name that is not one either,
    # in any form (`Pages`, `doc.pages`, `_bound_pages`), as a pipe step's or a parallel branch's `result`
    # or `batch_as`, or a PipeBatch's `input_item_name`; or a plain `batch_over` taking the `_bound_`
    # prefix the runtime reserves for the bound list of a dotted `batch_over`, the one check a plain
    # `batch_over` gets. A binding step's `result` is a stored name too, refused as BINDING_STEP_INVALID.
    # Detected at blueprint parse time; a dotted input name whose root the same `inputs` table declares
    # carries the enrichment the fix planner turns into deleting the key.
    INVALID_INPUT_NAME = "invalid_input_name"
    UNKNOWN_PIPE_TYPE = "unknown_pipe_type"
    # A `[pipe.x]` section declared no `type` yet carries fields beyond the signature contract
    # (`description`, `inputs`, `output`). The author is describing an implementation without naming
    # its type — the counterpart to UNKNOWN_PIPE_TYPE (a declared-but-invalid type).
    MISSING_PIPE_TYPE = "missing_pipe_type"
    BATCH_ITEM_NAME_COLLISION = "batch_item_name_collision"

    # A PipeSequence step whose shape breaks the binding-step rules: a step carrying both `pipe` and `from`,
    # a binding step without `result` or carrying a pipe step's `nb_output`, `multiple_output`, `batch_over`
    # or `batch_as`, a binding `result` that is not a plain input name, a `from` outside the path grammar, or
    # a binding step in a PipeParallel's `branches`. Detected at blueprint parse time, as the schema does.
    BINDING_STEP_INVALID = "binding_step_invalid"
    # A binding step's `from` path that the declared structures cannot walk: a segment naming no field, a
    # segment after a leaf, a dict or a list with no `item_type`, a concept with no walkable structure, or a
    # path ending on a list with no `item_type`. Detected when the sequence is validated against the library.
    BINDING_PATH_UNRESOLVED = "binding_path_unresolved"

    # Presence-marker grammar misuse, detected at blueprint parse time: a presence marker
    # (`?` or `!`) combined with a multiplicity suffix, or `!` on an output (D1, D4 of the
    # optionals design).
    OPTIONAL_MARKER_INVALID = "optional_marker_invalid"

    # Static absence-taint violations (D6/D7/D11 of the optionals design): a maybe-absent slot
    # escaping through a non-optional controller boundary; a `continue`-reachable PipeCondition
    # without a `?` output; an unguarded template reference to a declared-optional input; a
    # required structure field fed by a maybe-absent PipeParallel branch; a PipeCompose construct whose
    # `from` path reads a declared-optional input into a required field, or under `list_to_dict_keyed_by`.
    OPTIONAL_NOT_HANDLED = "optional_not_handled"
    OPTIONAL_OUTPUT_REQUIRED = "optional_output_required"
    OPTIONAL_INPUT_UNGUARDED = "optional_input_unguarded"
    OPTIONAL_BRANCH_REQUIRED_FIELD = "optional_branch_required_field"
    OPTIONAL_INPUT_REQUIRED_FIELD = "optional_input_required_field"

    # A template reads a name starting with an underscore that is not one of an input's declared
    # metadata fields (`_stuff_name`, `_content_class`, `_concept_code`, `_stuff_code`). The template
    # sandbox refuses such a read at render time; the load-time lint names the pipe and the template.
    TEMPLATE_PRIVATE_NAME = "template_private_name"

    # Advisory-only (rides the validation report's `warnings` array, never raised as an error):
    # a `!` (force) input whose slot is guaranteed present in every analyzed flow — the
    # assertion can never fire.
    OPTIONAL_FORCE_REDUNDANT = "optional_force_redundant"

    # Advisory-only (rides the validation report's `warnings` array, never raised as an error):
    # a gating input of an entry pipe whose concept declares no required field — the empty object
    # satisfies the declaration, so "the caller must supply this" can enforce nothing.
    INPUT_PRESENCE_VACUOUS = "input_presence_vacuous"

    # Blueprint parse-time concept error: a bundle declares a concept whose code collides with a
    # native Pipelex concept (`Text`, `Number`, …). Structurally suppressible — set only at the
    # single `validate_concept_keys` raise site — so the fix planner keys on it safely.
    NATIVE_CONCEPT_REDECLARATION = "native_concept_redeclaration"

    # Wiring / reference-resolution failures, detected when validating a pipe's contract against the
    # merged library (a referenced concept or dependency pipe does not resolve). A bundle's `main_pipe` naming
    # no pipe the bundle defines is an unresolved pipe too, found at blueprint parse time and told apart by its
    # `field_path`, `main_pipe`.
    UNRESOLVED_CONCEPT = "unresolved_concept"
    UNRESOLVED_PIPE_DEPENDENCY = "unresolved_pipe_dependency"
    # A reference to a pipe of another method package, by its address, when the package cannot be resolved: not
    # installed with fetch-on-miss off, an address this runtime cannot fetch, or a fetch that failed. The item sits on
    # the first pipe naming the package, with the reference as written, `<address>->domain.code`, as its missing pipe.
    UNRESOLVED_PACKAGE_DEPENDENCY = "unresolved_package_dependency"
    # A reference from outside a dependency package to a pipe the package loads but does not export: the pipe
    # exists, so the remedy is to export it in the package or to call one of its public pipes.
    UNEXPORTED_PIPE_DEPENDENCY = "unexported_pipe_dependency"

    # A pipe's model field names a handle, alias, preset or waterfall its model deck does not define,
    # refused when the pipe is built. The item carries the field's path, the reference as written, the
    # model type and the deck's close matches, so the author can pick one.
    UNKNOWN_MODEL = "unknown_model"

    # A PipeFunc whose function_name names no function the step may call: the module is not in the method tree, the
    # function is not a top-level def or async def of it decorated with @pipe_func(), or a top-level module of the
    # tree shares its name with a standard-library module or one importable outside the tree. Detected when the pipe
    # is validated against the library, from the module's syntax tree, without running Python.
    PIPE_FUNC_FUNCTION_REFUSED = "pipe_func_function_refused"

    # A contract fact or a choice option that is misplaced or invalid, on a structure field, an input slot or a concept:
    # a fact whose value breaks its key's rules, a fact on a site of a value class it does not apply to, a fact on a slot
    # holding no plain value, facts contradicting each other, an example or a default breaking the site's constraints, or
    # two options sharing a value or a label. Detected at blueprint parse time where the site's class is known there, and
    # once the library's concepts are known for a site typed by a concept. The item's `params` carry `fact`, `reason`
    # and `field_path`, the parameters of the standard's `method.contract_fact_invalid`.
    CONTRACT_FACT_INVALID = "contract_fact_invalid"

    # Advisory-only (rides the validation report's `warnings` array, never raised as an error): a `choices` list holding
    # an empty string option, or two string options sharing a value. Bundles written before option tables could hold such
    # lists, so it never refuses one; the same fault in an option table is refused as CONTRACT_FACT_INVALID. The item's
    # `params` carry `field_path` and `reason` (`empty_value` or `duplicate_value`), the standard's
    # `method.choice_option_dubious`.
    CHOICE_OPTION_DUBIOUS = "choice_option_dubious"

    # Generic fallback for unexpected validation errors
    UNKNOWN_VALIDATION_ERROR = "unknown_validation_error"

    @property
    def is_controller_input_drift(self) -> bool:
        """True for the input-drift trio the fix planner can act on when enriched."""
        match self:
            case (
                PipeValidationErrorType.MISSING_INPUT_VARIABLE
                | PipeValidationErrorType.EXTRANEOUS_INPUT_VARIABLE
                | PipeValidationErrorType.INPUT_STUFF_SPEC_MISMATCH
            ):
                return True
            case (
                PipeValidationErrorType.INADEQUATE_OUTPUT_CONCEPT
                | PipeValidationErrorType.INADEQUATE_OUTPUT_MULTIPLICITY
                | PipeValidationErrorType.LLM_OUTPUT_CANNOT_BE_IMAGE
                | PipeValidationErrorType.LLM_SETTING_REFUSED_BY_MODEL
                | PipeValidationErrorType.INVALID_PIPE_CODE_SYNTAX
                | PipeValidationErrorType.INVALID_INPUT_NAME
                | PipeValidationErrorType.UNKNOWN_PIPE_TYPE
                | PipeValidationErrorType.MISSING_PIPE_TYPE
                | PipeValidationErrorType.BATCH_ITEM_NAME_COLLISION
                | PipeValidationErrorType.BINDING_STEP_INVALID
                | PipeValidationErrorType.BINDING_PATH_UNRESOLVED
                | PipeValidationErrorType.OPTIONAL_MARKER_INVALID
                | PipeValidationErrorType.OPTIONAL_NOT_HANDLED
                | PipeValidationErrorType.OPTIONAL_OUTPUT_REQUIRED
                | PipeValidationErrorType.OPTIONAL_INPUT_UNGUARDED
                | PipeValidationErrorType.TEMPLATE_PRIVATE_NAME
                | PipeValidationErrorType.OPTIONAL_BRANCH_REQUIRED_FIELD
                | PipeValidationErrorType.OPTIONAL_INPUT_REQUIRED_FIELD
                | PipeValidationErrorType.OPTIONAL_FORCE_REDUNDANT
                | PipeValidationErrorType.INPUT_PRESENCE_VACUOUS
                | PipeValidationErrorType.NATIVE_CONCEPT_REDECLARATION
                | PipeValidationErrorType.UNRESOLVED_CONCEPT
                | PipeValidationErrorType.UNRESOLVED_PIPE_DEPENDENCY
                | PipeValidationErrorType.UNRESOLVED_PACKAGE_DEPENDENCY
                | PipeValidationErrorType.UNEXPORTED_PIPE_DEPENDENCY
                | PipeValidationErrorType.UNKNOWN_MODEL
                | PipeValidationErrorType.PIPE_FUNC_FUNCTION_REFUSED
                | PipeValidationErrorType.CONTRACT_FACT_INVALID
                | PipeValidationErrorType.CHOICE_OPTION_DUBIOUS
                | PipeValidationErrorType.UNKNOWN_VALIDATION_ERROR
            ):
                return False

    @property
    def is_inadequate_output(self) -> bool:
        """True for the output-mismatch pair the fix planner can act on when enriched."""
        match self:
            case PipeValidationErrorType.INADEQUATE_OUTPUT_CONCEPT | PipeValidationErrorType.INADEQUATE_OUTPUT_MULTIPLICITY:
                return True
            case (
                PipeValidationErrorType.MISSING_INPUT_VARIABLE
                | PipeValidationErrorType.EXTRANEOUS_INPUT_VARIABLE
                | PipeValidationErrorType.INPUT_STUFF_SPEC_MISMATCH
                | PipeValidationErrorType.LLM_OUTPUT_CANNOT_BE_IMAGE
                | PipeValidationErrorType.LLM_SETTING_REFUSED_BY_MODEL
                | PipeValidationErrorType.INVALID_PIPE_CODE_SYNTAX
                | PipeValidationErrorType.INVALID_INPUT_NAME
                | PipeValidationErrorType.UNKNOWN_PIPE_TYPE
                | PipeValidationErrorType.MISSING_PIPE_TYPE
                | PipeValidationErrorType.BATCH_ITEM_NAME_COLLISION
                | PipeValidationErrorType.BINDING_STEP_INVALID
                | PipeValidationErrorType.BINDING_PATH_UNRESOLVED
                | PipeValidationErrorType.OPTIONAL_MARKER_INVALID
                | PipeValidationErrorType.OPTIONAL_NOT_HANDLED
                | PipeValidationErrorType.OPTIONAL_OUTPUT_REQUIRED
                | PipeValidationErrorType.OPTIONAL_INPUT_UNGUARDED
                | PipeValidationErrorType.TEMPLATE_PRIVATE_NAME
                | PipeValidationErrorType.OPTIONAL_BRANCH_REQUIRED_FIELD
                | PipeValidationErrorType.OPTIONAL_INPUT_REQUIRED_FIELD
                | PipeValidationErrorType.OPTIONAL_FORCE_REDUNDANT
                | PipeValidationErrorType.INPUT_PRESENCE_VACUOUS
                | PipeValidationErrorType.NATIVE_CONCEPT_REDECLARATION
                | PipeValidationErrorType.UNRESOLVED_CONCEPT
                | PipeValidationErrorType.UNRESOLVED_PIPE_DEPENDENCY
                | PipeValidationErrorType.UNRESOLVED_PACKAGE_DEPENDENCY
                | PipeValidationErrorType.UNEXPORTED_PIPE_DEPENDENCY
                | PipeValidationErrorType.UNKNOWN_MODEL
                | PipeValidationErrorType.PIPE_FUNC_FUNCTION_REFUSED
                | PipeValidationErrorType.CONTRACT_FACT_INVALID
                | PipeValidationErrorType.CHOICE_OPTION_DUBIOUS
                | PipeValidationErrorType.UNKNOWN_VALIDATION_ERROR
            ):
                return False

    @property
    def is_inadequate_output_multiplicity(self) -> bool:
        """True only for the multiplicity-mismatch case.

        The required/provided concept-ref suffix appended by the error categorizer is suppressed
        for this case: a multiplicity mismatch has the same concept on both sides by definition
        (the concept-compatibility check passed just before it fired), so the suffix would print
        two identical refs and its list-repr brackets would masquerade as `[]` multiplicity syntax.
        """
        match self:
            case PipeValidationErrorType.INADEQUATE_OUTPUT_MULTIPLICITY:
                return True
            case (
                PipeValidationErrorType.MISSING_INPUT_VARIABLE
                | PipeValidationErrorType.EXTRANEOUS_INPUT_VARIABLE
                | PipeValidationErrorType.INPUT_STUFF_SPEC_MISMATCH
                | PipeValidationErrorType.INADEQUATE_OUTPUT_CONCEPT
                | PipeValidationErrorType.LLM_OUTPUT_CANNOT_BE_IMAGE
                | PipeValidationErrorType.LLM_SETTING_REFUSED_BY_MODEL
                | PipeValidationErrorType.INVALID_PIPE_CODE_SYNTAX
                | PipeValidationErrorType.INVALID_INPUT_NAME
                | PipeValidationErrorType.UNKNOWN_PIPE_TYPE
                | PipeValidationErrorType.MISSING_PIPE_TYPE
                | PipeValidationErrorType.BATCH_ITEM_NAME_COLLISION
                | PipeValidationErrorType.BINDING_STEP_INVALID
                | PipeValidationErrorType.BINDING_PATH_UNRESOLVED
                | PipeValidationErrorType.OPTIONAL_MARKER_INVALID
                | PipeValidationErrorType.OPTIONAL_NOT_HANDLED
                | PipeValidationErrorType.OPTIONAL_OUTPUT_REQUIRED
                | PipeValidationErrorType.OPTIONAL_INPUT_UNGUARDED
                | PipeValidationErrorType.TEMPLATE_PRIVATE_NAME
                | PipeValidationErrorType.OPTIONAL_BRANCH_REQUIRED_FIELD
                | PipeValidationErrorType.OPTIONAL_INPUT_REQUIRED_FIELD
                | PipeValidationErrorType.OPTIONAL_FORCE_REDUNDANT
                | PipeValidationErrorType.INPUT_PRESENCE_VACUOUS
                | PipeValidationErrorType.NATIVE_CONCEPT_REDECLARATION
                | PipeValidationErrorType.UNRESOLVED_CONCEPT
                | PipeValidationErrorType.UNRESOLVED_PIPE_DEPENDENCY
                | PipeValidationErrorType.UNRESOLVED_PACKAGE_DEPENDENCY
                | PipeValidationErrorType.UNEXPORTED_PIPE_DEPENDENCY
                | PipeValidationErrorType.UNKNOWN_MODEL
                | PipeValidationErrorType.PIPE_FUNC_FUNCTION_REFUSED
                | PipeValidationErrorType.CONTRACT_FACT_INVALID
                | PipeValidationErrorType.CHOICE_OPTION_DUBIOUS
                | PipeValidationErrorType.UNKNOWN_VALIDATION_ERROR
            ):
                return False

    @property
    def is_native_concept_redeclaration(self) -> bool:
        """True for the blueprint-channel native-concept redeclaration the fix planner strips."""
        match self:
            case PipeValidationErrorType.NATIVE_CONCEPT_REDECLARATION:
                return True
            case (
                PipeValidationErrorType.MISSING_INPUT_VARIABLE
                | PipeValidationErrorType.EXTRANEOUS_INPUT_VARIABLE
                | PipeValidationErrorType.INPUT_STUFF_SPEC_MISMATCH
                | PipeValidationErrorType.INADEQUATE_OUTPUT_CONCEPT
                | PipeValidationErrorType.INADEQUATE_OUTPUT_MULTIPLICITY
                | PipeValidationErrorType.LLM_OUTPUT_CANNOT_BE_IMAGE
                | PipeValidationErrorType.LLM_SETTING_REFUSED_BY_MODEL
                | PipeValidationErrorType.INVALID_PIPE_CODE_SYNTAX
                | PipeValidationErrorType.INVALID_INPUT_NAME
                | PipeValidationErrorType.UNKNOWN_PIPE_TYPE
                | PipeValidationErrorType.MISSING_PIPE_TYPE
                | PipeValidationErrorType.BATCH_ITEM_NAME_COLLISION
                | PipeValidationErrorType.BINDING_STEP_INVALID
                | PipeValidationErrorType.BINDING_PATH_UNRESOLVED
                | PipeValidationErrorType.OPTIONAL_MARKER_INVALID
                | PipeValidationErrorType.OPTIONAL_NOT_HANDLED
                | PipeValidationErrorType.OPTIONAL_OUTPUT_REQUIRED
                | PipeValidationErrorType.OPTIONAL_INPUT_UNGUARDED
                | PipeValidationErrorType.TEMPLATE_PRIVATE_NAME
                | PipeValidationErrorType.OPTIONAL_BRANCH_REQUIRED_FIELD
                | PipeValidationErrorType.OPTIONAL_INPUT_REQUIRED_FIELD
                | PipeValidationErrorType.OPTIONAL_FORCE_REDUNDANT
                | PipeValidationErrorType.INPUT_PRESENCE_VACUOUS
                | PipeValidationErrorType.UNRESOLVED_CONCEPT
                | PipeValidationErrorType.UNRESOLVED_PIPE_DEPENDENCY
                | PipeValidationErrorType.UNRESOLVED_PACKAGE_DEPENDENCY
                | PipeValidationErrorType.UNEXPORTED_PIPE_DEPENDENCY
                | PipeValidationErrorType.UNKNOWN_MODEL
                | PipeValidationErrorType.PIPE_FUNC_FUNCTION_REFUSED
                | PipeValidationErrorType.CONTRACT_FACT_INVALID
                | PipeValidationErrorType.CHOICE_OPTION_DUBIOUS
                | PipeValidationErrorType.UNKNOWN_VALIDATION_ERROR
            ):
                return False

    @property
    def is_invalid_pipe_code_syntax(self) -> bool:
        """True for the invalid-pipe-code-syntax error the fix planner strips when it is enriched.

        Gates entry to ``strip-namespace``; the planner still requires the ``stripped_pipe_code``
        enrichment, so un-strippable syntax errors (malformed codes, cross-package dotted refs)
        fall through as ``None`` even though they share this ``error_type``.
        """
        match self:
            case PipeValidationErrorType.INVALID_PIPE_CODE_SYNTAX:
                return True
            case (
                PipeValidationErrorType.MISSING_INPUT_VARIABLE
                | PipeValidationErrorType.EXTRANEOUS_INPUT_VARIABLE
                | PipeValidationErrorType.INPUT_STUFF_SPEC_MISMATCH
                | PipeValidationErrorType.INADEQUATE_OUTPUT_CONCEPT
                | PipeValidationErrorType.INADEQUATE_OUTPUT_MULTIPLICITY
                | PipeValidationErrorType.LLM_OUTPUT_CANNOT_BE_IMAGE
                | PipeValidationErrorType.LLM_SETTING_REFUSED_BY_MODEL
                | PipeValidationErrorType.INVALID_INPUT_NAME
                | PipeValidationErrorType.UNKNOWN_PIPE_TYPE
                | PipeValidationErrorType.MISSING_PIPE_TYPE
                | PipeValidationErrorType.BATCH_ITEM_NAME_COLLISION
                | PipeValidationErrorType.BINDING_STEP_INVALID
                | PipeValidationErrorType.BINDING_PATH_UNRESOLVED
                | PipeValidationErrorType.OPTIONAL_MARKER_INVALID
                | PipeValidationErrorType.OPTIONAL_NOT_HANDLED
                | PipeValidationErrorType.OPTIONAL_OUTPUT_REQUIRED
                | PipeValidationErrorType.OPTIONAL_INPUT_UNGUARDED
                | PipeValidationErrorType.TEMPLATE_PRIVATE_NAME
                | PipeValidationErrorType.OPTIONAL_BRANCH_REQUIRED_FIELD
                | PipeValidationErrorType.OPTIONAL_INPUT_REQUIRED_FIELD
                | PipeValidationErrorType.OPTIONAL_FORCE_REDUNDANT
                | PipeValidationErrorType.INPUT_PRESENCE_VACUOUS
                | PipeValidationErrorType.NATIVE_CONCEPT_REDECLARATION
                | PipeValidationErrorType.UNRESOLVED_CONCEPT
                | PipeValidationErrorType.UNRESOLVED_PIPE_DEPENDENCY
                | PipeValidationErrorType.UNRESOLVED_PACKAGE_DEPENDENCY
                | PipeValidationErrorType.UNEXPORTED_PIPE_DEPENDENCY
                | PipeValidationErrorType.UNKNOWN_MODEL
                | PipeValidationErrorType.PIPE_FUNC_FUNCTION_REFUSED
                | PipeValidationErrorType.CONTRACT_FACT_INVALID
                | PipeValidationErrorType.CHOICE_OPTION_DUBIOUS
                | PipeValidationErrorType.UNKNOWN_VALIDATION_ERROR
            ):
                return False

    @property
    def is_invalid_input_name(self) -> bool:
        """True for the invalid-input-name refusal, which the fix planner acts on when it is enriched.

        Gates entry to ``delete-redundant-dotted-input``; the planner still requires the
        ``redundant_input_name`` enrichment, so a lone dotted name or a malformed one, whose repair is the
        author's to choose, falls through as ``None`` even though it shares this ``error_type``.
        """
        match self:
            case PipeValidationErrorType.INVALID_INPUT_NAME:
                return True
            case (
                PipeValidationErrorType.MISSING_INPUT_VARIABLE
                | PipeValidationErrorType.EXTRANEOUS_INPUT_VARIABLE
                | PipeValidationErrorType.INPUT_STUFF_SPEC_MISMATCH
                | PipeValidationErrorType.INADEQUATE_OUTPUT_CONCEPT
                | PipeValidationErrorType.INADEQUATE_OUTPUT_MULTIPLICITY
                | PipeValidationErrorType.LLM_OUTPUT_CANNOT_BE_IMAGE
                | PipeValidationErrorType.LLM_SETTING_REFUSED_BY_MODEL
                | PipeValidationErrorType.INVALID_PIPE_CODE_SYNTAX
                | PipeValidationErrorType.UNKNOWN_PIPE_TYPE
                | PipeValidationErrorType.MISSING_PIPE_TYPE
                | PipeValidationErrorType.BATCH_ITEM_NAME_COLLISION
                | PipeValidationErrorType.BINDING_STEP_INVALID
                | PipeValidationErrorType.BINDING_PATH_UNRESOLVED
                | PipeValidationErrorType.OPTIONAL_MARKER_INVALID
                | PipeValidationErrorType.OPTIONAL_NOT_HANDLED
                | PipeValidationErrorType.OPTIONAL_OUTPUT_REQUIRED
                | PipeValidationErrorType.OPTIONAL_INPUT_UNGUARDED
                | PipeValidationErrorType.TEMPLATE_PRIVATE_NAME
                | PipeValidationErrorType.OPTIONAL_BRANCH_REQUIRED_FIELD
                | PipeValidationErrorType.OPTIONAL_INPUT_REQUIRED_FIELD
                | PipeValidationErrorType.OPTIONAL_FORCE_REDUNDANT
                | PipeValidationErrorType.INPUT_PRESENCE_VACUOUS
                | PipeValidationErrorType.NATIVE_CONCEPT_REDECLARATION
                | PipeValidationErrorType.UNRESOLVED_CONCEPT
                | PipeValidationErrorType.UNRESOLVED_PIPE_DEPENDENCY
                | PipeValidationErrorType.UNRESOLVED_PACKAGE_DEPENDENCY
                | PipeValidationErrorType.UNEXPORTED_PIPE_DEPENDENCY
                | PipeValidationErrorType.UNKNOWN_MODEL
                | PipeValidationErrorType.PIPE_FUNC_FUNCTION_REFUSED
                | PipeValidationErrorType.CONTRACT_FACT_INVALID
                | PipeValidationErrorType.CHOICE_OPTION_DUBIOUS
                | PipeValidationErrorType.UNKNOWN_VALIDATION_ERROR
            ):
                return False

    @property
    def is_unknown_model(self) -> bool:
        """True for the unknown-model refusal, which the fix planner renames when the deck offers one close match."""
        match self:
            case PipeValidationErrorType.UNKNOWN_MODEL:
                return True
            case (
                PipeValidationErrorType.MISSING_INPUT_VARIABLE
                | PipeValidationErrorType.EXTRANEOUS_INPUT_VARIABLE
                | PipeValidationErrorType.INPUT_STUFF_SPEC_MISMATCH
                | PipeValidationErrorType.INADEQUATE_OUTPUT_CONCEPT
                | PipeValidationErrorType.INADEQUATE_OUTPUT_MULTIPLICITY
                | PipeValidationErrorType.LLM_OUTPUT_CANNOT_BE_IMAGE
                | PipeValidationErrorType.LLM_SETTING_REFUSED_BY_MODEL
                | PipeValidationErrorType.INVALID_PIPE_CODE_SYNTAX
                | PipeValidationErrorType.INVALID_INPUT_NAME
                | PipeValidationErrorType.UNKNOWN_PIPE_TYPE
                | PipeValidationErrorType.MISSING_PIPE_TYPE
                | PipeValidationErrorType.BATCH_ITEM_NAME_COLLISION
                | PipeValidationErrorType.BINDING_STEP_INVALID
                | PipeValidationErrorType.BINDING_PATH_UNRESOLVED
                | PipeValidationErrorType.OPTIONAL_MARKER_INVALID
                | PipeValidationErrorType.OPTIONAL_NOT_HANDLED
                | PipeValidationErrorType.OPTIONAL_OUTPUT_REQUIRED
                | PipeValidationErrorType.OPTIONAL_INPUT_UNGUARDED
                | PipeValidationErrorType.TEMPLATE_PRIVATE_NAME
                | PipeValidationErrorType.OPTIONAL_BRANCH_REQUIRED_FIELD
                | PipeValidationErrorType.OPTIONAL_INPUT_REQUIRED_FIELD
                | PipeValidationErrorType.OPTIONAL_FORCE_REDUNDANT
                | PipeValidationErrorType.INPUT_PRESENCE_VACUOUS
                | PipeValidationErrorType.NATIVE_CONCEPT_REDECLARATION
                | PipeValidationErrorType.UNRESOLVED_CONCEPT
                | PipeValidationErrorType.UNRESOLVED_PIPE_DEPENDENCY
                | PipeValidationErrorType.UNRESOLVED_PACKAGE_DEPENDENCY
                | PipeValidationErrorType.UNEXPORTED_PIPE_DEPENDENCY
                | PipeValidationErrorType.PIPE_FUNC_FUNCTION_REFUSED
                | PipeValidationErrorType.CONTRACT_FACT_INVALID
                | PipeValidationErrorType.CHOICE_OPTION_DUBIOUS
                | PipeValidationErrorType.UNKNOWN_VALIDATION_ERROR
            ):
                return False


class PipeFactoryErrorType(StrEnum):
    """Types of pipe factory errors.

    These error types are raised during pipe creation from blueprints.
    """

    UNKNOWN_CONCEPT = "unknown_concept"

    # Generic fallback for unexpected factory errors
    UNKNOWN_FACTORY_ERROR = "unknown_factory_error"


class ValidationResidualErrorType(StrEnum):
    """The ``error_type`` of a failure no validation stage classifies into a code.

    There is exactly one that names itself: a dry-run failure is raised as an error object, a
    ``DryRunError`` carrying one located failure per pipe whose dry run failed, so each of its items is
    tagged with that exception's own class name.

    The items no code identifies — the parse-level residual, for a bundle that could not be turned
    into a blueprint at all (a TOML-syntax error, an empty blueprint, an elaborator failure), and a
    pydantic error no categorizer knows — carry no ``error_type`` and therefore no member here. That
    is not an omission: they stand for many distinct underlying errors, and inventing one code for all
    of them would tell a consumer it knows which fault occurred when it does not. Their message is the
    authoritative diagnostic.
    """

    DRY_RUN_ERROR = "DryRunError"


class HintLintErrorType(StrEnum):
    """Advisory intent-hints lint findings (spec: intent-hints.md).

    Every member is advisory-only: it rides the validation report's ``warnings`` array and never
    makes a verdict invalid — hints are non-normative, and well-formed unknown content is
    preserved, only warned about. A separate enum rather than new ``PipeValidationErrorType``
    members because hints attach to concepts and structure fields too, so the pipe enum is the
    wrong home.
    """

    # A hint key the pinned standard version does not define (it defines `intent`, `role` and `part` for a value, and
    # `stage`, `task`, `focus` and `stakes` for a step).
    HINT_UNKNOWN_KEY = "hint_unknown_key"
    # An `intent` value outside the closed vocabulary.
    HINT_UNKNOWN_INTENT = "hint_unknown_intent"
    # A known `intent` word on a site it does not apply to (e.g. `rating` on a text-valued site, or any word on a pipe).
    HINT_INAPPLICABLE_INTENT = "hint_inapplicable_intent"
    # A `role` value outside the closed vocabulary (`subject`, `context`, `guidance`, `reference`, `setting`).
    HINT_UNKNOWN_ROLE = "hint_unknown_role"
    # A `role` on a site other than an input slot: a concept, a structure field or a pipe.
    HINT_INAPPLICABLE_ROLE = "hint_inapplicable_role"
    # A `part` value outside the closed vocabulary (`title`, `summary`, `verdict`, `metric`, `body`, `evidence`, `detail`).
    HINT_UNKNOWN_PART = "hint_unknown_part"
    # A `part` on a site other than a structure field, or on a field it does not apply to (`title` on a number field).
    HINT_INAPPLICABLE_PART = "hint_inapplicable_part"
    # A second field of one structure holding the `title`, the `summary` or the `verdict`, which one field at most should hold.
    HINT_DUPLICATE_PART = "hint_duplicate_part"
    # A `stage` value outside the closed vocabulary (`intake`, `research`, `analysis`, `judgment`, `drafting`, ...).
    HINT_UNKNOWN_STAGE = "hint_unknown_stage"
    # A `stage` on a site other than a pipe: a concept, a structure field or an input slot.
    HINT_INAPPLICABLE_STAGE = "hint_inapplicable_stage"
    # A `task` value outside the closed vocabulary (`extraction`, `classification`, `scoring`, ...).
    HINT_UNKNOWN_TASK = "hint_unknown_task"
    # A `task` on a site other than a pipe.
    HINT_INAPPLICABLE_TASK = "hint_inapplicable_task"
    # A `focus` value outside the closed vocabulary (`key`, `standard`, `minor`).
    HINT_UNKNOWN_FOCUS = "hint_unknown_focus"
    # A `focus` on a site other than a pipe.
    HINT_INAPPLICABLE_FOCUS = "hint_inapplicable_focus"
    # A `stakes` value outside the closed vocabulary (`high`).
    HINT_UNKNOWN_STAKES = "hint_unknown_stakes"
    # A `stakes` on a site other than a pipe.
    HINT_INAPPLICABLE_STAKES = "hint_inapplicable_stakes"


class TemplateCheckErrorType(StrEnum):
    """Advisory findings of a ``PipeDocGen`` step's template check (the engine's ``check_template``).

    Every member is advisory-only: it rides the validation report's ``warnings`` array and never makes a
    verdict invalid. An error finding of the same check fails the step's dry run instead, and is reported as
    the ``DryRunError`` item every failed dry run is. A separate enum rather than a new
    ``PipeValidationErrorType`` member because the finding is not the pipe's validation: the dry run hands the
    step's template file to its engine, which reads it in a way only the engine can, and reports in its own
    words. Its locators are the template file and the place in it the engine names.
    """

    # A warning finding of the template check: an Excel defined name or a PowerPoint shape name that matches no
    # input field, a Markdown field that would print its markup, a cell or a shape marked Markdown that is filled
    # from a value that is not text, or whatever else the engine reports as a warning.
    TEMPLATE_CHECK_WARNING = "template_check_warning"


class ValidationCoverageErrorType(StrEnum):
    """Advisory findings about what a validation's dry runs covered.

    A validation dry-runs the pipes its main pipe reaches, and only those: a pipe the main pipe never runs proves
    nothing about the method, so it is not dry-run, and the report's ``warnings`` name it instead. Advisory-only, like
    the template check's findings: the verdict stays valid.
    """

    # A pipe of the method that its main pipe never runs, through any controller: it is not dry-run, so not validated.
    UNUSED_PIPE = "unused_pipe"


ValidationErrorType: TypeAlias = (
    PipeValidationErrorType
    | PipeFactoryErrorType
    | ValidationResidualErrorType
    | HintLintErrorType
    | TemplateCheckErrorType
    | ValidationCoverageErrorType
)
"""The type of a bundle-validation diagnostic's ``error_type``.

``ValidationErrorItem.error_type`` is typed against this alias, which is what makes the registry
*closed* rather than merely documented: a value outside these enums cannot be constructed
onto the wire, so the enumeration below and the values a consumer actually observes cannot
disagree.
"""

VALIDATION_ERROR_TYPES: tuple[ValidationErrorType, ...] = (
    *PipeValidationErrorType,
    *PipeFactoryErrorType,
    *ValidationResidualErrorType,
    *HintLintErrorType,
    *TemplateCheckErrorType,
    *ValidationCoverageErrorType,
)
"""Every ``error_type`` a bundle-validation diagnostic can carry, in a deterministic order.

Ordered by contributing enum, then by declaration order within it — so a generated artifact keyed
on this registry (the MTHDS Test Corpus tag vocabulary is the first) is stable across runs and a
new member shows up as one added line rather than a reshuffle.

The contributing enums are value-disjoint, and that is a property worth stating rather than assuming:
were two of them to share a wire value, ``error_type`` would stop identifying the fault and the
alias above would resolve it to whichever enum pydantic tried first. It is gated by
``tests/unit/pipelex/errors/test_validation_error_types.py``.

Membership says a value is *reachable on the wire*, never that it is a useful coverage target.
The advisory-only members ride the validation report's ``warnings`` array and never an invalid
verdict; the two ``unknown_*`` fallbacks fire on states no author can ask for. A consumer that
needs to exercise each fault — the corpus's ``error.*`` axis — excludes those in its own
generator, with a stated reason per exclusion, rather than pruning them from the runtime truth here.
"""
