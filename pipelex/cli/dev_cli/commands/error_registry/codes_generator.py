"""The generator of ``pipelex/errors/registry/pipelex_codes.py``: the Pipelex codes and their typed parameters.

For each code of the registry the module holds a member of ``PipelexErrorCode`` and a frozen,
closed and strict pydantic model of its parameters, so that whoever raises a code builds its parameters
with the types the registry declares and none it does not, a value of another type being refused
rather than coerced:

- ``identifier`` and ``caller_text`` are ``str``, ``integer`` is ``int``;
- ``seconds`` is a ``float`` and ``bytes`` an ``int``, neither ever negative;
- ``sha256`` is a ``str`` of lowercase hexadecimal;
- ``enum`` is the ``Literal`` of its values, and ``list`` a ``list`` of its items' type, each item
  constrained as a parameter of that type is;
- an optional parameter is its type or ``None``, ``None`` by default.

Each model also names its code and its operator-only parameters, which an implementation leaves out of
every problem it answers to a caller. The text is written so that ``ruff format`` leaves it as it is,
which the test suite checks by regenerating it.
"""

from __future__ import annotations

import json
import textwrap
from typing import TYPE_CHECKING

from pipelex.cli.dev_cli.commands.error_registry.exceptions import ErrorRegistryError
from pipelex.errors.registry.registry_document import RegistryItemType, RegistryParam, RegistryParamType
from pipelex.tools.misc.string_utils import snake_to_pascal_case

if TYPE_CHECKING:
    from pipelex.errors.registry.registry_document import ErrorRegistryDocument, RegistryEntry

# The builtins the generated annotations name. A field named after one would shadow it in the class's namespace,
# where pydantic resolves the annotations, so that a later field's `str` or `int` would name that field's default.
ANNOTATION_BUILTIN_NAMES = frozenset({"str", "int", "float", "bool", "list", "frozenset"})

_LINE_LENGTH = 150
_DOCSTRING_WIDTH = 110
_SHA256_PATTERN = "^[0-9a-f]{64}$"


def _local_code(*, registry: ErrorRegistryDocument, code: str) -> str:
    """A code without the registry's prefix, which the generated names leave out."""
    if registry.prefix is not None and code.startswith(f"{registry.prefix}."):
        return code[len(registry.prefix) + 1 :]
    return code


def code_member_name(*, registry: ErrorRegistryDocument, code: str) -> str:
    """The ``PipelexErrorCode`` member of a code: its family and name, upper-cased, such as ``BILLING_PLAN_LIMIT``."""
    return _local_code(registry=registry, code=code).replace(".", "_").upper()


def params_class_name(*, registry: ErrorRegistryDocument, code: str) -> str:
    """The parameters model of a code: its family and name in PascalCase, then ``Params``, such as ``BillingPlanLimitParams``."""
    return snake_to_pascal_case(_local_code(registry=registry, code=code).replace(".", "_")) + "Params"


class _Imports:
    """Which names the generated module uses, so that it imports exactly those."""

    def __init__(self) -> None:
        self.uses_annotated = False
        self.uses_literal = False
        self.uses_field = False


def _literal(*, values: list[str]) -> str:
    return "Literal[" + ", ".join(json.dumps(value) for value in values) + "]"


def _scalar_annotation(*, scalar_type: RegistryParamType, values: list[str] | None, imports: _Imports) -> str:
    match scalar_type:
        case RegistryParamType.IDENTIFIER | RegistryParamType.CALLER_TEXT | RegistryParamType.SHA256:
            return "str"
        case RegistryParamType.INTEGER | RegistryParamType.BYTES:
            return "int"
        case RegistryParamType.SECONDS:
            return "float"
        case RegistryParamType.ENUM:
            imports.uses_literal = True
            return _literal(values=values or [])
        case RegistryParamType.LIST:
            msg = "a list's items are of a scalar type"
            raise ErrorRegistryError(msg)


def _scalar_constraints(*, scalar_type: RegistryParamType) -> list[str]:
    """The field constraints a scalar type adds to its Python type: none for a list, whose items carry their own."""
    match scalar_type:
        case RegistryParamType.SECONDS | RegistryParamType.BYTES:
            return ["ge=0"]
        case RegistryParamType.SHA256:
            return [f"pattern={json.dumps(_SHA256_PATTERN)}"]
        case (
            RegistryParamType.IDENTIFIER | RegistryParamType.INTEGER | RegistryParamType.ENUM | RegistryParamType.CALLER_TEXT | RegistryParamType.LIST
        ):
            return []


def _item_annotation(*, item_type: RegistryItemType, imports: _Imports) -> str:
    """The annotation of a list's item: its scalar's Python type, constrained as a parameter of that type is."""
    annotation = _scalar_annotation(scalar_type=item_type.item_type, values=item_type.values, imports=imports)
    constraints = _scalar_constraints(scalar_type=item_type.item_type)
    if not constraints:
        return annotation
    imports.uses_annotated = True
    imports.uses_field = True
    return f"Annotated[{annotation}, Field({', '.join(constraints)})]"


def _field_line(*, param_name: str, param: RegistryParam, imports: _Imports) -> str:
    """The line declaring one parameter's field."""
    annotation: str
    if param.param_type.is_list:
        if param.items is None:
            msg = f"the list parameter {param_name} declares no items"
            raise ErrorRegistryError(msg)
        annotation = f"list[{_item_annotation(item_type=param.items, imports=imports)}]"
    else:
        annotation = _scalar_annotation(scalar_type=param.param_type, values=param.values, imports=imports)
    constraints = _scalar_constraints(scalar_type=param.param_type)
    if param.optional:
        annotation = f"{annotation} | None"
        if constraints:
            imports.uses_field = True
            return f"    {param_name}: {annotation} = Field(default=None, {', '.join(constraints)})"
        return f"    {param_name}: {annotation} = None"
    if constraints:
        imports.uses_field = True
        return f"    {param_name}: {annotation} = Field({', '.join(constraints)})"
    return f"    {param_name}: {annotation}"


_DOCSTRING_FAULT = "cannot be written into a docstring as it stands: it holds a backslash or a closing quote"


def _breaks_a_docstring(*, text: str) -> bool:
    """Whether a text would change or end the docstring it is written into: a backslash, or a closing quote."""
    return "\\" in text or '"""' in text or text.endswith('"')


def _docstring_text(*, text: str, where: str) -> str:
    if _breaks_a_docstring(text=text):
        msg = f"{where} {_DOCSTRING_FAULT}"
        raise ErrorRegistryError(msg)
    return text


def generated_code_errors(*, registry: ErrorRegistryDocument, where: str) -> list[str]:
    """The titles, descriptions and parameters the generated Python cannot hold as they stand.

    A code's title and each parameter's description go into a docstring, where a backslash or a closing
    quote would change or end it, and each parameter's field is one line, which must stay within the line
    length the formatter keeps. The generator refuses either, so the checks report them first, as faults of
    the source, rather than leave the generator to stop on the first one.
    """
    errors: list[str] = []
    for entry in registry.codes:
        here = f"{where}: {entry.code}"
        if _breaks_a_docstring(text=entry.title):
            errors.append(f"{here}: title {_DOCSTRING_FAULT}")
        for param_name, param in entry.params.items():
            if _breaks_a_docstring(text=param.description):
                errors.append(f"{here}: params.{param_name}.description {_DOCSTRING_FAULT}")
            if len(_field_line(param_name=param_name, param=param, imports=_Imports())) > _LINE_LENGTH:
                errors.append(f"{here}: the field of the parameter {param_name} runs past {_LINE_LENGTH} characters")
    return errors


def _params_class(*, registry: ErrorRegistryDocument, entry: RegistryEntry, imports: _Imports) -> list[str]:
    class_name = params_class_name(registry=registry, code=entry.code)
    member_name = code_member_name(registry=registry, code=entry.code)
    lines = [f"class {class_name}(PipelexErrorParams):"]
    title = _docstring_text(text=entry.title, where=f"{entry.code}: title")
    lines.append(f'    """The parameters of `{entry.code}`.')
    lines.append("")
    lines.extend(textwrap.wrap(f"{title}.", width=_DOCSTRING_WIDTH, initial_indent="    ", subsequent_indent="    ", break_long_words=False))
    if entry.params:
        lines.append("")
        lines.append("    Attributes:")
        for param_name, param in entry.params.items():
            description = _docstring_text(text=param.description, where=f"{entry.code}: params.{param_name}.description")
            wrapped = textwrap.wrap(
                f"{param_name}: {description}",
                width=_DOCSTRING_WIDTH,
                initial_indent="        ",
                subsequent_indent="            ",
                break_long_words=False,
                break_on_hyphens=False,
            )
            lines.extend(wrapped)
    lines.append('    """')
    lines.append("")
    lines.append(f"    code: ClassVar[PipelexErrorCode] = PipelexErrorCode.{member_name}")
    operator_only = [param_name for param_name, param in entry.params.items() if param.operator_only]
    if operator_only:
        names = ", ".join(json.dumps(param_name) for param_name in operator_only)
        lines.append(f"    operator_only_params: ClassVar[frozenset[str]] = frozenset({{{names}}})")
    if entry.params:
        lines.append("")
        for param_name, param in entry.params.items():
            line = _field_line(param_name=param_name, param=param, imports=imports)
            if len(line) > _LINE_LENGTH:
                msg = f"{entry.code}: the field of the parameter {param_name} runs past {_LINE_LENGTH} characters"
                raise ErrorRegistryError(msg)
            lines.append(line)
    return lines


def _string_argument_lines(*, name: str, text: str, indent: str) -> list[str]:
    """A keyword argument holding a string, on one line when it fits, else as an implicit concatenation of word runs.

    ``ruff format`` keeps a parenthesized concatenation whose joined form does not fit on one line, and joins one
    that does, so the text is split only when its one-line form runs past the line length, which keeps the
    generated module as the formatter leaves it.
    """
    one_line = f"{indent}{name}={json.dumps(text)},"
    if len(one_line) <= _LINE_LENGTH:
        return [one_line]
    part_indent = f"{indent}    "
    room = _LINE_LENGTH - len(part_indent) - 2
    parts: list[str] = []
    current = ""
    for word in text.split(" "):
        candidate = f"{current} {word}" if current else word
        if current and len(json.dumps(candidate + " ")) > room:
            parts.append(current + " ")
            current = word
        else:
            current = candidate
    parts.append(current)
    return [f"{indent}{name}=(", *(f"{part_indent}{json.dumps(part)}" for part in parts), f"{indent}),"]


def _entries_lines(*, registry: ErrorRegistryDocument) -> list[str]:
    """The lines declaring ``PipelexErrorEntry`` and ``PIPELEX_ERROR_ENTRIES``, every code's title, verdict and templates.

    The runtime reads a code's title, domain, retry verdict, status, step kinds and templates from this table
    rather than from the snapshot, so that classifying an error and rendering its problem never reads a file: an
    error is built anywhere, inside a Temporal workflow's sandbox included.
    """
    lines = [
        "",
        "",
        "class PipelexErrorEntry(NamedTuple):",
        '    """What the registry declares about a Pipelex code that classifying an error and rendering its problem need.',
        "",
        "    Attributes:",
        "        title: The code's short title, the same for every occurrence.",
        "        domain: Who must act, from the MTHDS protocol's closed list of domains.",
        "        retry: Whether repeating the operation can succeed: ``no``, ``yes`` or ``outcome_unknown``.",
        "        status: The HTTP status of an answer the code is the body of, ``None`` for a code raised otherwise.",
        "        tolerable: Whether the output marker ``??`` turns a failure with the code into an absence.",
        "        stops_batch: Whether a batch starts no other item once one failed with the code.",
        "        detail: The template of the sentence that states one occurrence, naming parameters as ``{name}``.",
        "        actor_step: The kind of the step aimed at the domain's actor.",
        "        actor_step_detail: The template of the sentence of the step aimed at the domain's actor.",
        "        other_step: The kind of the step aimed at any other reader.",
        "        other_step_detail: The template of the sentence of the step aimed at any other reader.",
        '    """',
        "",
        "    title: str",
        "    domain: str",
        "    retry: str",
        "    status: int | None",
        "    tolerable: bool",
        "    stops_batch: bool",
        "    detail: str",
        "    actor_step: str",
        "    actor_step_detail: str",
        "    other_step: str",
        "    other_step_detail: str",
        "",
        "",
        "PIPELEX_ERROR_ENTRIES: dict[PipelexErrorCode, PipelexErrorEntry] = {",
    ]
    argument_indent = "        "
    for entry in registry.codes:
        member_name = code_member_name(registry=registry, code=entry.code)
        title = _docstring_text(text=entry.title, where=f"{entry.code}: title")
        lines.append(f"    PipelexErrorCode.{member_name}: PipelexErrorEntry(")
        lines.extend(_string_argument_lines(name="title", text=title, indent=argument_indent))
        lines.extend(
            [
                f"{argument_indent}domain={json.dumps(str(entry.domain))},",
                f"{argument_indent}retry={json.dumps(str(entry.retry))},",
                f"{argument_indent}status={entry.status},",
                f"{argument_indent}tolerable={entry.is_tolerable},",
                f"{argument_indent}stops_batch={entry.is_batch_stopping},",
            ]
        )
        lines.extend(_string_argument_lines(name="detail", text=entry.detail, indent=argument_indent))
        lines.append(f"{argument_indent}actor_step={json.dumps(str(entry.steps.actor.kind))},")
        lines.extend(_string_argument_lines(name="actor_step_detail", text=entry.steps.actor.detail, indent=argument_indent))
        lines.append(f"{argument_indent}other_step={json.dumps(str(entry.steps.other.kind))},")
        lines.extend(_string_argument_lines(name="other_step_detail", text=entry.steps.other.detail, indent=argument_indent))
        lines.append("    ),")
    lines.append("}")
    lines.append('"""The title, verdict and templates of every Pipelex code."""')
    return lines


def render_pipelex_codes(*, registry: ErrorRegistryDocument) -> str:
    """The text of ``pipelex_codes.py`` for a registry."""
    imports = _Imports()
    body: list[str] = [
        "",
        "class PipelexErrorCode(StrEnum):",
        '    """Every code of the Pipelex error registry."""',
        "",
    ]
    body.extend(f"    {code_member_name(registry=registry, code=entry.code)} = {json.dumps(entry.code)}" for entry in registry.codes)
    body.extend(
        [
            "",
            "",
            "class PipelexErrorParams(BaseModel):",
            '    """The parameters of a Pipelex code: the base of each code\'s own model, closed, frozen and strict.',
            "",
            '    Strict, so that a value of another type is refused rather than coerced: a line given as ``"3"`` or',
            "    ``True`` is refused rather than read as an integer. An integer is still accepted where a number of",
            "    seconds is declared.",
            "",
            "    Attributes:",
            "        code: The code whose parameters the model holds.",
            "        operator_only_params: The parameters that only whoever runs the runtime may read, which an",
            "            implementation leaves out of every problem it answers to a caller.",
            '    """',
            "",
            '    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)',
            "",
            "    code: ClassVar[PipelexErrorCode]",
            "    operator_only_params: ClassVar[frozenset[str]] = frozenset()",
        ]
    )
    for entry in registry.codes:
        body.extend(["", ""])
        body.extend(_params_class(registry=registry, entry=entry, imports=imports))
    body.extend(
        [
            "",
            "",
            "PIPELEX_ERROR_PARAMS: dict[PipelexErrorCode, type[PipelexErrorParams]] = {",
        ]
    )
    for entry in registry.codes:
        member_name = code_member_name(registry=registry, code=entry.code)
        body.append(f"    PipelexErrorCode.{member_name}: {params_class_name(registry=registry, code=entry.code)},")
    body.append("}")
    body.append('"""The parameters model of every Pipelex code."""')
    body.extend(_entries_lines(registry=registry))

    typing_names = ["ClassVar", "NamedTuple"]
    if imports.uses_annotated:
        typing_names.append("Annotated")
    if imports.uses_literal:
        typing_names.append("Literal")
    typing_names.sort()
    pydantic_names = ["BaseModel", "ConfigDict", "Field"] if imports.uses_field else ["BaseModel", "ConfigDict"]
    header = [
        '"""The Pipelex error codes and the typed parameters of each, generated from ``pipelex-error-registry.yaml``.',
        "",
        "Generated by ``pipelex-dev generate-error-registry`` (``make generate-error-registry``): never edit it by",
        "hand. The registry beside it is the single source, and the test suite fails when this module is not what",
        "the generator writes from it.",
        '"""',
        "",
        "from __future__ import annotations",
        "",
        "from enum import StrEnum",
        f"from typing import {', '.join(typing_names)}",
        "",
        f"from pydantic import {', '.join(pydantic_names)}",
        "",
    ]
    return "\n".join([*header, *body]) + "\n"
