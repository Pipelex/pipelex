from typing import Any, ClassVar

from mthds.protocol.problem.models import ProblemLocation
from mthds.protocol.problem.registry import CoreCode, InputWrongMultiplicityExpected
from typing_extensions import override

from pipelex.base_exceptions import PipelexError
from pipelex.cogt.inference.error_classification import UserAction, UserActionKind
from pipelex.errors.error_code_declaration import ABSTRACT_ERROR, ErrorCodeDeclaration, ErrorCodeSet
from pipelex.errors.problem import make_location
from pipelex.tools.misc.exceptions import ContextProviderError


class WorkingMemoryFactoryError(PipelexError):
    error_code = CoreCode.RUNTIME_UNEXPECTED


class WorkingMemoryError(PipelexError):
    error_code: ClassVar[ErrorCodeDeclaration] = ABSTRACT_ERROR


class WorkingMemoryConsistencyError(WorkingMemoryError):
    error_code = CoreCode.RUNTIME_UNEXPECTED


class MemoryTransportError(WorkingMemoryError):
    """A working memory handed to a leaf could not be typed again where the leaf runs."""

    error_code = CoreCode.RUNTIME_UNEXPECTED


class WorkingMemoryVariableError(WorkingMemoryError, ContextProviderError):
    error_code: ClassVar[ErrorCodeDeclaration] = ABSTRACT_ERROR


class WorkingMemoryTypeError(WorkingMemoryVariableError):
    """The method reads a variable as a type it does not hold; ``input.invalid`` for an empty list where an item is read."""

    error_code = ErrorCodeSet(default=CoreCode.METHOD_WIRING_INVALID, others=(CoreCode.INPUT_INVALID,))


class WorkingMemoryStuffAttributeNotFoundError(WorkingMemoryVariableError):
    """The method reads an attribute a variable does not have; ``method.template_private_name`` for a private one."""

    error_code = ErrorCodeSet(default=CoreCode.METHOD_WIRING_INVALID, others=(CoreCode.METHOD_TEMPLATE_PRIVATE_NAME,))


class WorkingMemoryStuffNotFoundError(WorkingMemoryVariableError):
    # Not classified as the caller's fault: a step that names a variable nothing produces, a batch
    # over one included, is refused when the bundle loads, so a miss at run time is the runtime's own
    # bookkeeping going wrong, not a mistake in the caller's method.
    error_code = CoreCode.RUNTIME_UNEXPECTED

    def __init__(self, message: str, variable_name: str, pipe_code: str | None = None, concept_code: str | None = None):
        super().__init__(message, variable_name)
        self.pipe_code = pipe_code
        self.concept_code = concept_code


class WorkingMemoryFileNotHandedOverError(WorkingMemoryError):
    """A function asked its working memory for the local copy of a file that was not handed to it.

    A `PipeFunc` step hands its function the files of the inputs it declares and no other file of the run, for the
    duration of the call: the method declares the input, or the function asks for a file it was given. The class is what
    a step reports of what its function raised, so its name says what happened, and the message never quotes the
    file's URL.
    """

    error_code = CoreCode.METHOD_WIRING_INVALID


class WorkingMemoryNewFileError(WorkingMemoryError):
    """A function asked its working memory for the path of a new file it could not be given.

    A `PipeFunc` step gives its function a directory of its own for the files it returns, for the duration of the call:
    the function asks for a path there by a plain file name, never by a path. The class is what a step reports of what
    its function raised, so its name says what happened.
    """

    error_code = CoreCode.METHOD_WIRING_INVALID


class InputShapingError(PipelexError):
    """Base for signature-driven input-shaping failures (Smart Inputs, D4).

    Every subclass describes a fault in the *caller's own* provided inputs — the input name,
    the declared concept, what was provided, and the expected shape rendered from the pipe's
    signature. Each subclass carries an ``input.`` code (the caller can fix it).

    Each subclass sets a per-instance ``user_action`` (advice tailored to the specific failure)
    rather than a class-level one, because the actionable fix differs per failure mode.

    The message is the operator's diagnostics, so what the caller needs in order to act rides the problem: the input
    as the ``input`` parameter and ``location.input``, and the facts each factory knows as the parameters its code's
    template declares, such as the counts of ``input.wrong_multiplicity`` or the concepts of ``input.wrong_concept``.
    The ``field`` of ``input.invalid`` is the dotted path of the field that fails inside the value when the refusal
    names one, and the input's own name, the root of every such path, when the whole value is at fault.
    """

    error_code: ClassVar[ErrorCodeDeclaration] = ABSTRACT_ERROR

    def __init__(
        self,
        message: str,
        *,
        variable_name: str,
        user_action: UserAction | None = None,
        shaping_params: dict[str, Any] | None = None,
    ):
        self.variable_name = variable_name
        self.shaping_params = dict(shaping_params or {})
        if user_action is not None:
            self.user_action = user_action
        super().__init__(message)

    @override
    def problem_params(self) -> dict[str, Any]:
        params: dict[str, Any] = {"input": self.variable_name, **self.shaping_params}
        if params.get("field") is None:
            params["field"] = self.variable_name
        return params

    @override
    def problem_location(self) -> ProblemLocation | None:
        return make_location(input_name=self.variable_name)


class WrongScalarKindError(InputShapingError):
    """A provided bare value has the wrong JSON kind for the declared concept (D5).

    E.g. a string for a Number-refining input, a boolean for a Text input. No cross-type parsing
    is attempted — JSON already distinguishes scalars — so the mismatch is a hard error.
    """

    error_code = CoreCode.INPUT_INVALID

    @classmethod
    def make(
        cls,
        *,
        variable_name: str,
        declared_concept_ref: str,
        expected_kind: str,
        provided_description: str,
        expected_shape: str,
    ) -> "WrongScalarKindError":
        message = (
            f"Input '{variable_name}' declares concept '{declared_concept_ref}', which expects {expected_kind}, "
            f"but you provided {provided_description}.\nExpected shape:\n{expected_shape}"
        )
        user_action = UserAction(kind=UserActionKind.CHANGE_INPUT, detail=f"Provide {expected_kind} for input '{variable_name}'.")
        return cls(message, variable_name=variable_name, user_action=user_action)


class ListWhereSingularError(InputShapingError):
    """A list was provided where the signature declares a single value (D2)."""

    error_code = CoreCode.INPUT_WRONG_MULTIPLICITY

    @classmethod
    def make(
        cls,
        *,
        variable_name: str,
        declared_concept_ref: str,
        provided_description: str,
        provided_count: int,
        expected_shape: str,
    ) -> "ListWhereSingularError":
        message = (
            f"Input '{variable_name}' declares a single '{declared_concept_ref}', but you provided {provided_description}. "
            f"A list where a single value is declared is ambiguous.\nExpected shape:\n{expected_shape}"
        )
        user_action = UserAction(
            kind=UserActionKind.CHANGE_INPUT,
            detail=f"Provide a single value for input '{variable_name}', or declare it as a list ('{declared_concept_ref}[]') in the method.",
        )
        shaping_params = {"expected": InputWrongMultiplicityExpected.SINGLE, "provided_count": provided_count}
        return cls(message, variable_name=variable_name, user_action=user_action, shaping_params=shaping_params)


class MultiplicityCountMismatchError(InputShapingError):
    """A fixed-count list input received the wrong number of items (D2)."""

    error_code = CoreCode.INPUT_WRONG_MULTIPLICITY

    @classmethod
    def make(
        cls,
        *,
        variable_name: str,
        declared_concept_ref: str,
        expected_count: int,
        provided_count: int,
        expected_shape: str,
    ) -> "MultiplicityCountMismatchError":
        message = (
            f"Input '{variable_name}' declares exactly {expected_count} items of '{declared_concept_ref}' "
            f"('{declared_concept_ref}[{expected_count}]'), but you provided {provided_count}.\nExpected shape:\n{expected_shape}"
        )
        user_action = UserAction(
            kind=UserActionKind.CHANGE_INPUT,
            detail=f"Provide exactly {expected_count} items for input '{variable_name}'.",
        )
        shaping_params = {"expected": InputWrongMultiplicityExpected.COUNT, "expected_count": expected_count, "provided_count": provided_count}
        return cls(message, variable_name=variable_name, user_action=user_action, shaping_params=shaping_params)


class StructureValidationError(InputShapingError):
    """A provided value failed to validate against the declared concept's structure (D4/D5).

    Covers a structured-concept dict missing a required field, a malformed ``{"url": ...}`` for a
    file concept, a non-ISO string for a Date concept — any value that is the right JSON kind but
    does not build into the declared content class. It also covers the bare values an input reading
    values by their own shape refuses (R8): one it has no reading for, such as a list of plain objects
    at a ``Dynamic`` input, where the fix is usually the input's declaration; one it reads as a concept
    the input does not accept, such as a string at a ``Choice`` input; the content of the declared
    concept sent without the envelope that names it, such as ``{"choice": "billing"}`` at a ``Choice``
    input; and a scalar at an input of a verdict native, such as a bare level at a ``Rating`` input.
    The last three are fixed in the value, sent in the expected shape.
    """

    error_code = ErrorCodeSet(default=CoreCode.INPUT_INVALID, others=(CoreCode.INPUT_WRONG_CONCEPT,))

    @classmethod
    def make(
        cls,
        *,
        variable_name: str,
        declared_concept_ref: str,
        reason: str,
        expected_shape: str,
        field: str | None = None,
    ) -> "StructureValidationError":
        """The refusal for a value of the right kind that does not build into the declared concept.

        ``field`` is the dotted path, inside the value, of the first field the build refused, when the build names one,
        which the caller reads as the problem's ``field`` parameter.
        """
        message = f"Input '{variable_name}' could not be built as '{declared_concept_ref}': {reason}\nExpected shape:\n{expected_shape}"
        user_action = UserAction(
            kind=UserActionKind.CHANGE_INPUT,
            detail=f"Fix input '{variable_name}' so it matches the expected shape for '{declared_concept_ref}'.",
        )
        return cls(message, variable_name=variable_name, user_action=user_action, shaping_params={"field": field})

    @classmethod
    def make_for_unreadable_bare_value(
        cls,
        *,
        variable_name: str,
        declared_concept_ref: str,
        provided_description: str,
        suggested_declaration: str,
        expected_shape: str,
    ) -> "StructureValidationError":
        """The refusal for a bare value that an input of this concept, which reads a value by its own shape, cannot read.

        The advice names the declaration to change rather than an envelope, because the person who
        sent the value usually also declared the input, and an envelope helps only a caller who knows
        a concept both compatible with the input and able to hold the value. `suggested_declaration`
        is the one that reads this value: `'JSON'` for an object, `'JSON[]'` for a list of objects,
        `'Anything'` or `'Anything[]'` for anything else.
        """
        message = (
            f"Input '{variable_name}' could not be built as '{declared_concept_ref}': you provided {provided_description}, "
            f"and an input of this concept reads a bare value by its own shape, with no reading for this one.\nExpected shape:\n{expected_shape}"
        )
        user_action = UserAction(
            kind=UserActionKind.CHANGE_INPUT,
            detail=(
                f"Declare input '{variable_name}' in the method as {suggested_declaration}, "
                "or as a concept with a structure that describes the value."
            ),
        )
        return cls(message, variable_name=variable_name, user_action=user_action)

    @classmethod
    def make_for_content_without_its_envelope(
        cls,
        *,
        variable_name: str,
        declared_concept_ref: str,
        provided_description: str,
        expected_shape: str,
    ) -> "StructureValidationError":
        """The refusal for the declared concept's own content, sent bare at an input that takes it in its envelope.

        An input of a native read bottom-up takes its value in the `{"concept", "content"}` envelope, so
        `{"choice": "billing"}` at a `Choice` input has no reading. The value is right in substance and
        wrong in form, so the advice is the expected shape: a declaration that reads the bare object, such
        as `JSON`, would discard the concept the method asked for.
        """
        message = (
            f"Input '{variable_name}' could not be built as '{declared_concept_ref}': you provided {provided_description}, "
            f"which is the content of a '{declared_concept_ref}' without the envelope that names its concept, "
            f"and an input of this concept takes its value in that envelope.\nExpected shape:\n{expected_shape}"
        )
        user_action = UserAction(
            kind=UserActionKind.CHANGE_INPUT,
            detail=f"Send input '{variable_name}' in the expected shape, which names its concept and spells out its content.",
        )
        return cls(message, variable_name=variable_name, user_action=user_action)

    @classmethod
    def make_for_scalar_at_a_verdict_input(
        cls,
        *,
        variable_name: str,
        declared_concept_ref: str,
        provided_description: str,
        expected_shape: str,
    ) -> "StructureValidationError":
        """The refusal for a scalar, or a list of scalars, at an input of a verdict native.

        A `Choice` or a `Rating` input takes its value in the `{"concept", "content"}` envelope, and a
        caller naturally sends a rating's level alone, as a `Number` input would take it. A number or a
        boolean has no reading there, since a verdict is more than its level, and a declaration that
        reads it, such as `Anything`, would discard the verdict the method branches on: the advice is the
        expected shape. A string, such as a choice's key, never reaches this refusal: it reads as a
        `Text`, which `make_for_bare_value_of_another_concept` refuses.
        """
        message = (
            f"Input '{variable_name}' could not be built as '{declared_concept_ref}': you provided {provided_description}, "
            f"and an input of this concept takes its value in the envelope that names its concept, with its content spelled out."
            f"\nExpected shape:\n{expected_shape}"
        )
        user_action = UserAction(
            kind=UserActionKind.CHANGE_INPUT,
            detail=f"Send input '{variable_name}' in the expected shape, which names its concept and spells out its content.",
        )
        return cls(message, variable_name=variable_name, user_action=user_action)

    @classmethod
    def make_for_bare_value_of_another_concept(
        cls,
        *,
        variable_name: str,
        declared_concept_ref: str,
        provided_description: str,
        built_concept_ref: str,
        expected_shape: str,
    ) -> "StructureValidationError":
        """The refusal for a bare value the bottom-up fallback reads as a concept the input does not accept.

        An input of a native read bottom-up (`Html`, `Page`, `SearchResult`, `Choice`, `Rating`) takes
        its value in its envelope, so a bare string there reads as a `Text`, which is no such native.
        The value is right in substance and wrong in form, so the advice is the expected shape, not a
        different declaration.
        """
        message = (
            f"Input '{variable_name}' could not be built as '{declared_concept_ref}': you provided {provided_description}, "
            f"which reads as '{built_concept_ref}', and a '{built_concept_ref}' is not a '{declared_concept_ref}'.\nExpected shape:\n{expected_shape}"
        )
        user_action = UserAction(
            kind=UserActionKind.CHANGE_INPUT,
            detail=f"Send input '{variable_name}' in the expected shape, which names its concept and spells out its content.",
        )
        shaping_params = {"expected": declared_concept_ref, "provided": built_concept_ref}
        return cls(message, variable_name=variable_name, user_action=user_action, shaping_params=shaping_params).with_error_code(
            CoreCode.INPUT_WRONG_CONCEPT
        )


class ExplicitConceptIncompatibleError(InputShapingError):
    """An explicit envelope/object names a concept incompatible with the declared one (D6).

    The escape-hatch ``{"concept": C, "content": ...}`` (and a directly-provided ``StuffContent``)
    is now checked: ``C`` must be compatible with — refine or equal — the declared concept.
    """

    error_code = CoreCode.INPUT_WRONG_CONCEPT

    @classmethod
    def make(
        cls,
        *,
        variable_name: str,
        declared_concept_ref: str,
        provided_concept_ref: str,
        expected_shape: str,
    ) -> "ExplicitConceptIncompatibleError":
        message = (
            f"Input '{variable_name}' declares concept '{declared_concept_ref}', but you provided a value typed as "
            f"'{provided_concept_ref}', which is not compatible with it.\nExpected shape:\n{expected_shape}"
        )
        user_action = UserAction(
            kind=UserActionKind.CHANGE_INPUT,
            detail=f"Provide a '{declared_concept_ref}' (or a concept that refines it) for input '{variable_name}'.",
        )
        shaping_params = {"expected": declared_concept_ref, "provided": provided_concept_ref}
        return cls(message, variable_name=variable_name, user_action=user_action, shaping_params=shaping_params)


class UnknownInputNameError(InputShapingError):
    """A provided input name is not declared by the pipe's signature (D8).

    With a signature in hand, an unknown name is a typo detector: the run fails loudly and lists
    the declared names, instead of silently carrying an input that is never read.
    """

    error_code = CoreCode.INPUT_UNEXPECTED

    @classmethod
    def make(cls, *, variable_name: str, declared_names: list[str]) -> "UnknownInputNameError":
        declared_display = ", ".join(f"'{name}'" for name in declared_names) if declared_names else "(none)"
        message = f"Input '{variable_name}' is not declared by this pipe. Declared inputs: {declared_display}."
        user_action = UserAction(
            kind=UserActionKind.CHANGE_INPUT,
            detail=f"Remove input '{variable_name}' or rename it to one of the declared inputs: {declared_display}.",
        )
        return cls(message, variable_name=variable_name, user_action=user_action)


class MissingItemRefusedError(InputShapingError):
    """A provided input carries an absence document, the mark of a missing item, where the input takes none.

    Only an input declared `X?[]` takes one, in the slot of an item of its list, and never in place of the list itself.
    """

    error_code = CoreCode.INPUT_INVALID

    @classmethod
    def make_for_whole_list(cls, *, variable_name: str, declared_concept_ref: str, expected_shape: str) -> "MissingItemRefusedError":
        message = (
            f"Input '{variable_name}' (declared as a list of '{declared_concept_ref}') was provided as an absence document. "
            f"A list as a whole is never absent.\nExpected shape:\n{expected_shape}"
        )
        user_action = UserAction(
            kind=UserActionKind.CHANGE_INPUT,
            detail=f"Provide a list for input '{variable_name}', an empty one when there is no item.",
        )
        return cls(message, variable_name=variable_name, user_action=user_action)

    @classmethod
    def make_for_item(cls, *, variable_name: str, declared_concept_ref: str, item_number: int, expected_shape: str) -> "MissingItemRefusedError":
        message = (
            f"Item {item_number} of input '{variable_name}' (declared '{declared_concept_ref}') is an absence document, which marks a missing "
            f"item, and only an input declared 'X?[]' takes one.\nExpected shape:\n{expected_shape}"
        )
        user_action = UserAction(
            kind=UserActionKind.CHANGE_INPUT,
            detail=(
                f"Leave the missing item out of input '{variable_name}', or have the pipe declare that input 'X?[]', with a '?' before the "
                "brackets, so that it reads the missing items too."
            ),
        )
        return cls(message, variable_name=variable_name, user_action=user_action)

    @classmethod
    def make_for_unreadable_document(
        cls, *, variable_name: str, declared_concept_ref: str, item_number: int, reason: str, expected_shape: str
    ) -> "MissingItemRefusedError":
        message = (
            f"Item {item_number} of input '{variable_name}' (declared '{declared_concept_ref}') is marked absent, but it is not a valid absence "
            f"document: {reason}\nExpected shape:\n{expected_shape}"
        )
        user_action = UserAction(
            kind=UserActionKind.CHANGE_INPUT,
            detail=(
                f"Write the missing item of input '{variable_name}' as an object holding '_absent': true, a 'variable_name', the 'kind' "
                "'not_provided' and a 'reason'."
            ),
        )
        return cls(message, variable_name=variable_name, user_action=user_action)


class NullInputError(InputShapingError):
    """A provided input value is ``null`` at the top level (D9).

    Absence is expressed by *omitting* the key (Optionals), never by a null value, so a top-level
    null is a hard error rather than a silently-dropped or mis-shaped input.
    """

    error_code = CoreCode.INPUT_INVALID

    @classmethod
    def make(cls, *, variable_name: str, declared_concept_ref: str, expected_shape: str) -> "NullInputError":
        message = (
            f"Input '{variable_name}' (declared '{declared_concept_ref}') was provided as null. "
            f"Absence is expressed by omitting the key, not by a null value.\nExpected shape:\n{expected_shape}"
        )
        user_action = UserAction(
            kind=UserActionKind.CHANGE_INPUT,
            detail=f"Provide a value for input '{variable_name}', or omit the key entirely if the input is optional.",
        )
        return cls(message, variable_name=variable_name, user_action=user_action)
