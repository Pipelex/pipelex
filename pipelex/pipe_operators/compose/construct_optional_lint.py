"""The lint of a PipeCompose construct over the pipe's optional (`?`) inputs.

A `from` path whose root is absent gives its field nothing (`StructuredContentComposer`), so neither a field that needs a
value nor a `list_to_dict_keyed_by`, which needs a list, may be fed from an input the pipe declares optional. And no field may
be fed from an input declared `X?[]`, whatever the field, since a field cannot hold the gap of a missing item. The lint reads
the declaration, as the template guard-lint does: an input marked `?` is refused even when every run happens to supply it.
"""

import inspect
from collections.abc import Iterator
from typing import Any, NamedTuple

from mthds.protocol.problem.registry import MethodOptionalUnhandledSite
from pydantic import BaseModel

from pipelex.core.pipes.exceptions import PipeValidationError
from pipelex.core.pipes.inputs.input_stuff_specs import InputStuffSpecs
from pipelex.core.stuffs.non_null_any import field_admits_none
from pipelex.pipe_operators.compose.construct_blueprint import ConstructBlueprint, ConstructFieldMethod
from pipelex.pipe_operators.compose.structured_content_composer import get_structure_class, is_str_choice
from pipelex.tools.misc.string_utils import get_root_from_dotted_path
from pipelex.validation_error_types import PipeValidationErrorType


class OptionalInputFinding(NamedTuple):
    """A construct field reading an optional input where a value is needed.

    `field_path` is the field's dotted path from the pipe's construct. `is_keyed` is for a `list_to_dict_keyed_by`, refused
    whatever field it feeds; otherwise the field is required, and `is_text_field` says whether a template can write it.
    """

    field_path: str
    from_path: str
    is_keyed: bool
    is_text_field: bool

    @property
    def input_name(self) -> str:
        return get_root_from_dotted_path(self.from_path)


def lint_construct_optional_inputs(
    *,
    pipe_code: str,
    domain_code: str,
    inputs: InputStuffSpecs,
    output_concept_ref: str,
    construct_blueprint: ConstructBlueprint,
    structure_class: type[BaseModel],
) -> None:
    """Raise `OPTIONAL_INPUT_REQUIRED_FIELD` when a `from` path of the construct, or of one nested in it, reads an optional
    input into a required field or under `list_to_dict_keyed_by`.

    Args:
        pipe_code: The pipe being validated (for the error).
        domain_code: The pipe's domain (for the error).
        inputs: The pipe's declared inputs, whose optional (`?`) ones drive the lint.
        output_concept_ref: The pipe's output concept (for the error).
        construct_blueprint: The pipe's construct.
        structure_class: The class the construct is composed as.
    """
    _refuse_reading_missing_items(
        pipe_code=pipe_code, domain_code=domain_code, inputs=inputs, output_concept_ref=output_concept_ref, construct_blueprint=construct_blueprint
    )
    optional_input_names = {input_name for input_name, stuff_spec in inputs.root.items() if stuff_spec.presence.is_optional}
    if not optional_input_names:
        return
    finding = _find_optional_input_needing_a_value(
        construct_blueprint=construct_blueprint, structure_class=structure_class, optional_input_names=optional_input_names
    )
    if finding is None:
        return
    raise PipeValidationError(
        message=_refusal_message(finding=finding, pipe_code=pipe_code, output_concept_ref=output_concept_ref),
        error_type=PipeValidationErrorType.OPTIONAL_INPUT_REQUIRED_FIELD,
        domain_code=domain_code,
        pipe_code=pipe_code,
        provided_concept_code=output_concept_ref,
        variable_names=[finding.input_name],
        field_name=f"construct.{finding.field_path}",
    ).with_params(input=finding.input_name, site=MethodOptionalUnhandledSite.CONSTRUCT_FIELD)


def _refuse_reading_missing_items(
    *, pipe_code: str, domain_code: str, inputs: InputStuffSpecs, output_concept_ref: str, construct_blueprint: ConstructBlueprint
) -> None:
    """Refuse a `from` path whose root is an input declared `X?[]`.

    Raises:
        PipeValidationError: `OPTIONAL_INPUT_REQUIRED_FIELD` naming the field and the input.
    """
    list_input_names = {input_name for input_name, stuff_spec in inputs.root.items() if stuff_spec.optional_items}
    if not list_input_names:
        return
    for field_path, from_path in _iter_from_paths(construct_blueprint=construct_blueprint, parent_path=""):
        input_name = get_root_from_dotted_path(from_path)
        if input_name not in list_input_names:
            continue
        concept_ref = inputs.root[input_name].concept.concept_ref
        msg = (
            f"In the construct of pipe '{pipe_code}', the field '{field_path}' of the output '{output_concept_ref}' copies '{from_path}' from "
            f"the input '{input_name}', declared '{concept_ref}?[]', and a field cannot hold a missing item. Declare the input "
            f"'{concept_ref}[]' to feed the items that exist, or write the field with a template that says which ones are missing."
        )
        raise PipeValidationError(
            message=msg,
            error_type=PipeValidationErrorType.OPTIONAL_INPUT_REQUIRED_FIELD,
            domain_code=domain_code,
            pipe_code=pipe_code,
            provided_concept_code=output_concept_ref,
            variable_names=[input_name],
            field_name=f"construct.{field_path}",
        ).with_params(input=input_name, site=MethodOptionalUnhandledSite.CONSTRUCT_FIELD)


def _iter_from_paths(*, construct_blueprint: ConstructBlueprint, parent_path: str) -> Iterator[tuple[str, str]]:
    """Every `from` path of the construct and of those nested in it, each with the dotted path of the field it feeds."""
    for field_name, field_blueprint in construct_blueprint.fields.items():
        field_path = f"{parent_path}{field_name}"
        match field_blueprint.method:
            case ConstructFieldMethod.FROM_VAR:
                if field_blueprint.from_path:
                    yield field_path, field_blueprint.from_path
            case ConstructFieldMethod.NESTED:
                if field_blueprint.nested is not None:
                    yield from _iter_from_paths(construct_blueprint=field_blueprint.nested, parent_path=f"{field_path}.")
            case ConstructFieldMethod.TEMPLATE | ConstructFieldMethod.FIXED:
                pass


def _find_optional_input_needing_a_value(
    *, construct_blueprint: ConstructBlueprint, structure_class: type[BaseModel], optional_input_names: set[str]
) -> OptionalInputFinding | None:
    """The first field of the construct, nested constructs included, that cannot do without the optional input it reads."""
    for field_name, field_blueprint in construct_blueprint.fields.items():
        field_info = structure_class.model_fields.get(field_name)
        match field_blueprint.method:
            case ConstructFieldMethod.FROM_VAR:
                from_path = field_blueprint.from_path
                if not from_path or get_root_from_dotted_path(from_path) not in optional_input_names:
                    continue
                is_keyed = bool(field_blueprint.list_to_dict_keyed_by)
                # The composer gives the field `None`, so this is the field its class would refuse.
                needs_a_value = field_info is not None and field_info.is_required() and not field_admits_none(field_info=field_info)
                if is_keyed or needs_a_value:
                    is_text_field = field_info is not None and _is_text_type(field_type=field_info.annotation)
                    return OptionalInputFinding(field_path=field_name, from_path=from_path, is_keyed=is_keyed, is_text_field=is_text_field)
            case ConstructFieldMethod.NESTED:
                nested_class = get_structure_class(annotation=field_info.annotation) if field_info is not None else None
                if field_blueprint.nested is None or nested_class is None:
                    # No structure says what the table's keys need. The composer refuses the table, whatever inputs it reads.
                    continue
                nested_finding = _find_optional_input_needing_a_value(
                    construct_blueprint=field_blueprint.nested, structure_class=nested_class, optional_input_names=optional_input_names
                )
                if nested_finding is not None:
                    return nested_finding._replace(field_path=f"{field_name}.{nested_finding.field_path}")
            case ConstructFieldMethod.TEMPLATE | ConstructFieldMethod.FIXED:
                # The guard-lint judges a template, and a fixed value reads no input.
                pass
    return None


def _is_text_type(*, field_type: Any) -> bool:
    """Whether a field holds a text, which is what a template renders: a `str`, a subclass of it or a choice among texts."""
    return is_str_choice(expected_type=field_type) or (inspect.isclass(field_type) and issubclass(field_type, str))


def _refusal_message(*, finding: OptionalInputFinding, pipe_code: str, output_concept_ref: str) -> str:
    """What the field reads, why it cannot do without it, and the remedies that work for that field."""
    input_name = finding.input_name
    field_label = f"In the construct of pipe '{pipe_code}', the field '{finding.field_path}' of the output '{output_concept_ref}'"
    if finding.is_keyed:
        return (
            f"{field_label} converts '{finding.from_path}', read from the optional input '{input_name}', with `list_to_dict_keyed_by`, "
            f"which has no list to convert when the input is absent. Drop the `?` of the input '{input_name}', so that the pipe is "
            "skipped when the value is absent."
        )
    remedies = [
        "make the field optional (`required = false` in a bundle), with or without a `default_value`",
        f"drop the `?` of the input '{input_name}', so that the pipe is skipped when the value is absent",
    ]
    if finding.is_text_field:
        guarded_template = f"{{% if {input_name} %}}${finding.from_path}{{% else %}}...{{% endif %}}"
        remedies.append(f'write the field with a template that guards the input, such as `{{ template = "{guarded_template}" }}`')
    return (
        f"{field_label} is required, but it copies '{finding.from_path}' from the optional input '{input_name}' and has no value "
        f"when the input is absent. To fix it, {'; or '.join(remedies)}."
    )
