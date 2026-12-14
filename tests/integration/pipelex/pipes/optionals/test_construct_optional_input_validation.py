"""A construct's `from` path over a `?` input may not feed a required field, nor carry `list_to_dict_keyed_by`: the bundle is
refused when it loads (`PipeCompose.validate_output_with_library`), as `optional_input_required_field`. A field that may hold
nothing, or that has a default, takes the absence, and a plain input feeds any field.
"""

from typing import Annotated, Any, Callable, Literal

import pytest
from mthds.protocol.problem.registry import CoreCode, MethodOptionalUnhandledSite
from pydantic import BaseModel, Field

from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.pipes.exceptions import PipeValidationError
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.errors.problem import ProblemView
from pipelex.interpreter_hub import get_concept_library
from pipelex.pipe_machinery.pipe_factory import PipeFactory
from pipelex.pipe_operators.compose.pipe_compose import PipeCompose
from pipelex.pipe_operators.compose.pipe_compose_blueprint import PipeComposeBlueprint
from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.validate_bundle import validate_bundle
from pipelex.runtime_hub import get_class_registry
from pipelex.validation_error_types import PipeValidationErrorType

_DOMAIN_CODE = "test_optionals_construct_static"
_PIPE_CODE = "construct_static_label"


class ConstructStaticSlip(StructuredContent):
    """A structure nested in the label."""

    town: str | None = Field(default=None, description="The town the slip goes to, when it is known")
    reason: str = Field(description="Why the parcel comes back")


class ConstructStaticCounter(BaseModel):
    """A nested model which is no content of its own."""

    clerk: str = Field(description="Who took the parcel in")


class ConstructStaticLabel(StructuredContent):
    """A label whose every field can do without a value."""

    optional_note: str | None = Field(default=None, description="May hold nothing")
    defaulted_note: str = Field(default="standard", description="Takes its default over nothing")
    defaulted_nullable_note: str | None = Field(default="standard", description="Holds nothing over its default")
    slip: ConstructStaticSlip | None = Field(default=None, description="A nested structure")
    counter: ConstructStaticCounter | None = Field(default=None, description="A nested plain model")
    annotated_slip: Annotated[ConstructStaticSlip, "the slip"] | None = Field(default=None, description="An annotated nested structure")
    details: dict[str, Any] = Field(default_factory=dict, description="A free dict, which no structure describes")
    optional_lines: dict[str, Any] | None = Field(default=None, description="Lines by their key, when there are some")


class ConstructStaticRequiredText(StructuredContent):
    subject: str = Field(description="A required text")


class ConstructStaticRequiredChoice(StructuredContent):
    subject: Literal["fragile", "standard"] = Field(description="A required choice among texts")


class ConstructStaticRequiredNumber(StructuredContent):
    subject: float = Field(description="A required number")


class ConstructStaticRequiredNullableText(StructuredContent):
    subject: str | None = Field(description="A required text that admits `None`")


class ConstructStaticRequiredLines(StructuredContent):
    subject: dict[str, Any] = Field(description="Required lines by their key")


_OUTPUT_CLASSES: list[type[StructuredContent]] = [
    ConstructStaticLabel,
    ConstructStaticRequiredText,
    ConstructStaticRequiredChoice,
    ConstructStaticRequiredNumber,
    ConstructStaticRequiredNullableText,
    ConstructStaticRequiredLines,
]


def _make_compose(*, output_class: type[StructuredContent], construct: dict[str, Any], note_marker: str = "?") -> PipeCompose:
    concept_code = output_class.__name__
    get_concept_library().add_new_concept(
        concept=ConceptFactory.make(
            concept_code=concept_code,
            domain_code=_DOMAIN_CODE,
            description=f"Test output {concept_code}",
            structure_class_name=concept_code,
        )
    )
    return PipeFactory[PipeCompose].make_from_blueprint(
        domain_code=_DOMAIN_CODE,
        pipe_code=_PIPE_CODE,
        blueprint=PipeComposeBlueprint.model_validate(
            {
                "description": "Construct over a maybe-absent input",
                "inputs": {"note": f"Text{note_marker}"},
                "output": concept_code,
                "construct": construct,
            }
        ),
        concept_codes_from_the_same_domain=[concept_code],
    )


def _refusal_of(*, output_class: type[StructuredContent], construct: dict[str, Any]) -> PipeValidationError:
    compose = _make_compose(output_class=output_class, construct=construct)
    with pytest.raises(PipeValidationError) as exc_info:
        compose.validate_with_libraries()
    refusal = exc_info.value
    assert refusal.error_type == PipeValidationErrorType.OPTIONAL_INPUT_REQUIRED_FIELD
    assert refusal.resolve_error_code() == CoreCode.METHOD_OPTIONAL_UNHANDLED
    assert refusal.given_params == {"input": "note", "site": MethodOptionalUnhandledSite.CONSTRUCT_FIELD}
    assert refusal.variable_names == ["note"]
    assert refusal.pipe_code == _PIPE_CODE
    # Every refusal names the output and offers the one remedy that always works.
    assert f"'{_DOMAIN_CODE}.{output_class.__name__}'" in refusal.message
    assert "drop the `?`" in refusal.message.lower()
    return refusal


_BOAT_HIRE_BUNDLE = """
domain      = "boat_hire_slips"
description = "Writing the hire slip of a boat"
main_pipe   = "write_hire_slip"

[concept.HireSlip]
description = "The slip handed over with the boat"

[concept.HireSlip.structure]
boat    = {{ type = "text", description = "The boat hired", required = true }}
skipper = {{ type = "text", description = "Who is taking the helm", {skipper_presence} }}

[pipe.write_hire_slip]
type        = "PipeCompose"
description = "Puts the hire slip together"
inputs      = {{ boat = "Text", skipper = "{skipper_concept}" }}
output      = "HireSlip"

[pipe.write_hire_slip.construct]
boat    = {{ from = "boat" }}
skipper = {skipper_source}
"""


class TestConstructOptionalInputValidation:
    @classmethod
    def setup_class(cls):
        for output_class in _OUTPUT_CLASSES:
            get_class_registry().register_class(output_class)

    @pytest.mark.parametrize("from_path", ["note", "note.text"])
    def test_a_required_text_field_is_refused_and_may_be_a_guarded_template(self, from_path: str, load_empty_library: Callable[[], str]):
        load_empty_library()
        refusal = _refusal_of(output_class=ConstructStaticRequiredText, construct={"subject": {"from": from_path}})

        assert refusal.field_name == "construct.subject"
        assert "'subject'" in refusal.message
        assert f"'{from_path}'" in refusal.message
        assert "make the field optional (`required = false` in a bundle), with or without a `default_value`" in refusal.message
        assert f'{{ template = "{{% if note %}}${from_path}{{% else %}}...{{% endif %}}" }}' in refusal.message

    def test_a_required_choice_among_texts_may_be_a_guarded_template(self, load_empty_library: Callable[[], str]):
        load_empty_library()
        refusal = _refusal_of(output_class=ConstructStaticRequiredChoice, construct={"subject": {"from": "note"}})

        assert "{ template = " in refusal.message

    def test_a_required_field_no_template_can_write_is_not_offered_one(self, load_empty_library: Callable[[], str]):
        load_empty_library()
        refusal = _refusal_of(output_class=ConstructStaticRequiredNumber, construct={"subject": {"from": "note"}})

        assert "`default_value`" in refusal.message
        assert "template" not in refusal.message

    @pytest.mark.parametrize("from_path", ["note", "note.text"])
    @pytest.mark.parametrize("field_name", ["optional_note", "defaulted_note", "defaulted_nullable_note"])
    def test_a_field_that_can_do_without_its_source_is_accepted(self, field_name: str, from_path: str, load_empty_library: Callable[[], str]):
        load_empty_library()
        _make_compose(output_class=ConstructStaticLabel, construct={field_name: {"from": from_path}}).validate_with_libraries()

    def test_a_required_field_admitting_none_is_accepted(self, load_empty_library: Callable[[], str]):
        """A Python class may declare a field that has to be given and may be given `None`, as the composer gives it."""
        load_empty_library()
        _make_compose(output_class=ConstructStaticRequiredNullableText, construct={"subject": {"from": "note"}}).validate_with_libraries()

    @pytest.mark.parametrize(
        ("topic", "construct", "field_path"),
        [
            ("structured_concept", {"slip": {"reason": {"from": "note"}}}, "slip.reason"),
            ("annotated_structure", {"annotated_slip": {"reason": {"from": "note"}}}, "annotated_slip.reason"),
            ("plain_model", {"counter": {"clerk": {"from": "note.text"}}}, "counter.clerk"),
        ],
    )
    def test_a_nested_construct_is_judged_against_its_own_structure(
        self, topic: str, construct: dict[str, Any], field_path: str, load_empty_library: Callable[[], str]
    ):
        load_empty_library()
        refusal = _refusal_of(output_class=ConstructStaticLabel, construct=construct)

        assert f"'{field_path}'" in refusal.message, topic
        assert refusal.field_name == f"construct.{field_path}", topic

    def test_an_optional_field_of_a_nested_construct_is_accepted(self, load_empty_library: Callable[[], str]):
        load_empty_library()
        construct = {"slip": {"reason": "Not collected", "town": {"from": "note"}}}
        _make_compose(output_class=ConstructStaticLabel, construct=construct).validate_with_libraries()

    @pytest.mark.parametrize(
        ("topic", "output_class", "construct", "field_path"),
        [
            ("required", ConstructStaticRequiredLines, {"subject": {"from": "note.lines", "list_to_dict_keyed_by": "sku"}}, "subject"),
            ("optional", ConstructStaticLabel, {"optional_lines": {"from": "note.lines", "list_to_dict_keyed_by": "sku"}}, "optional_lines"),
            ("defaulted", ConstructStaticLabel, {"details": {"from": "note", "list_to_dict_keyed_by": "sku"}}, "details"),
        ],
    )
    def test_list_to_dict_keyed_by_is_refused_whatever_field_it_feeds(
        self, topic: str, output_class: type[StructuredContent], construct: dict[str, Any], field_path: str, load_empty_library: Callable[[], str]
    ):
        """The modifier needs a list, so neither a default, an optional field nor a template can stand in for the input."""
        load_empty_library()
        refusal = _refusal_of(output_class=output_class, construct=construct)

        assert f"'{field_path}'" in refusal.message, topic
        assert refusal.field_name == f"construct.{field_path}", topic
        assert "`list_to_dict_keyed_by`" in refusal.message, topic
        assert "default" not in refusal.message, topic
        assert "template" not in refusal.message, topic
        assert "make the field optional" not in refusal.message.lower(), topic

    def test_a_nested_table_under_a_dict_field_is_skipped(self, load_empty_library: Callable[[], str]):
        """This lint has nothing to judge the table against, since no structure says which keys of a free dict are required.
        The composer refuses the table, whatever its inputs, when the pipe is dry run.
        """
        load_empty_library()
        _make_compose(output_class=ConstructStaticLabel, construct={"details": {"reason": {"from": "note"}}}).validate_with_libraries()

    @pytest.mark.parametrize("note_marker", ["", "!"])
    @pytest.mark.parametrize(
        ("topic", "output_class", "construct"),
        [
            ("required", ConstructStaticRequiredText, {"subject": {"from": "note"}}),
            ("nested", ConstructStaticLabel, {"slip": {"reason": {"from": "note.text"}}}),
            ("list_to_dict", ConstructStaticRequiredLines, {"subject": {"from": "note.lines", "list_to_dict_keyed_by": "sku"}}),
        ],
    )
    def test_an_input_that_is_never_absent_feeds_any_field(
        self, topic: str, output_class: type[StructuredContent], construct: dict[str, Any], note_marker: str, load_empty_library: Callable[[], str]
    ):
        load_empty_library()
        compose = _make_compose(output_class=output_class, construct=construct, note_marker=note_marker)
        compose.validate_with_libraries()
        assert compose.code == _PIPE_CODE, topic

    @pytest.mark.asyncio
    async def test_the_bundle_is_refused_with_the_standard_code_and_site(self):
        bundle = _BOAT_HIRE_BUNDLE.format(skipper_presence="required = true", skipper_concept="Text?", skipper_source='{ from = "skipper" }')
        with pytest.raises(ValidateBundleError) as exc_info:
            await validate_bundle(mthds_contents=[bundle])

        (problem_item,) = exc_info.value.to_problem(view=ProblemView.CALLER).errors or []
        assert problem_item.code == CoreCode.METHOD_OPTIONAL_UNHANDLED
        assert problem_item.params is not None
        assert problem_item.params.as_wire() == {"pipe": "write_hire_slip", "input": "skipper", "site": MethodOptionalUnhandledSite.CONSTRUCT_FIELD}
        assert problem_item.location is not None
        assert problem_item.location.pipe == "write_hire_slip"
        assert problem_item.location.field == "construct.skipper"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("topic", "skipper_presence", "skipper_concept", "skipper_source"),
        [
            ("optional_field", "required = false", "Text?", '{ from = "skipper" }'),
            ("optional_defaulted_field", 'required = false, default_value = "to be named"', "Text?", '{ from = "skipper" }'),
            ("defaulted_field", 'default_value = "to be named"', "Text?", '{ from = "skipper" }'),
            ("plain_input", "required = true", "Text", '{ from = "skipper" }'),
            (
                "guarded_template",
                "required = true",
                "Text?",
                '{ template = "{% if skipper %}$skipper{% else %}to be named{% endif %}" }',
            ),
        ],
    )
    async def test_every_remedy_the_refusal_offers_makes_the_bundle_valid(
        self, topic: str, skipper_presence: str, skipper_concept: str, skipper_source: str
    ):
        bundle = _BOAT_HIRE_BUNDLE.format(skipper_presence=skipper_presence, skipper_concept=skipper_concept, skipper_source=skipper_source)
        result = await validate_bundle(mthds_contents=[bundle])
        assert result.pipes, topic
