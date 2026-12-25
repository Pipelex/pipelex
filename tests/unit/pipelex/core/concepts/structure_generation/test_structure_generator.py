from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Optional, cast

import pytest
from pydantic import create_model
from pytest_mock import MockerFixture

from pipelex.core.concepts.concept_structure_blueprint import ConceptStructureBlueprint, ConceptStructureBlueprintFieldType
from pipelex.core.concepts.helpers import normalize_structure_blueprint
from pipelex.core.concepts.structure_generation.exceptions import ConceptStructureGeneratorError, ConceptStructureValidationError
from pipelex.core.concepts.structure_generation.generator import StructureGenerator
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.json_content import JSONContent
from pipelex.core.stuffs.number_content import NumberContent
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.text_content import TextContent
from tests.unit.pipelex.core.concepts.structure_generation.class_shape import assert_same_class


def _make_base_beside_a_local_class_named_like_a_reference() -> type[StructuredContent]:
    """A content class defined in a function whose locals hold a class named like the forward reference `d__P`."""

    class d__P(StructuredContent):  # ruff: ignore[invalid-class-name]
        decoy: int

    class LocalBase(StructuredContent):
        pass

    assert d__P is not None
    return LocalBase


class TestStructureGenerator:
    def test_simple_structure_generation(self):
        """Test generation of a simple structure with basic fields."""
        structure_blueprint = {
            "name": ConceptStructureBlueprint(description="Name field", type=ConceptStructureBlueprintFieldType.TEXT, required=True),
            "age": ConceptStructureBlueprint(description="Age field", type=ConceptStructureBlueprintFieldType.INTEGER, required=False),
            "active": ConceptStructureBlueprint(
                description="Active status",
                type=ConceptStructureBlueprintFieldType.BOOLEAN,
                required=False,
                default_value=True,
            ),
        }

        generated_class = StructureGenerator().generate_from_structure_blueprint(class_name="TestModel", structure_blueprint=structure_blueprint)

        expected_code = '''\
class TestModel(StructuredContent):
    """Generated TestModel class"""

    name: str = Field(..., description="Name field")
    age: int | None = Field(default=None, description="Age field")
    active: bool = Field(default=True, description="Active status")
'''

        assert_same_class(generated_class, expected_source=expected_code)
        assert issubclass(generated_class, StructuredContent)

    def test_complex_types_generation(self):
        """Test generation with complex types like lists and dicts."""
        structure_blueprint = {
            "tags": ConceptStructureBlueprint(
                description="List of tags",
                type=ConceptStructureBlueprintFieldType.LIST,
                item_type="text",
                required=False,
            ),
            "metadata": ConceptStructureBlueprint(
                description="Metadata dictionary",
                type=ConceptStructureBlueprintFieldType.DICT,
                key_type="text",
                value_type="text",
                required=False,
            ),
            "scores": ConceptStructureBlueprint(
                description="List of scores",
                type=ConceptStructureBlueprintFieldType.LIST,
                item_type="number",
                required=True,
            ),
        }

        generated_class = StructureGenerator().generate_from_structure_blueprint(class_name="ComplexModel", structure_blueprint=structure_blueprint)

        expected_code = '''\
class ComplexModel(StructuredContent):
    """Generated ComplexModel class"""

    tags: list[str] | None = Field(default=None, description="List of tags")
    metadata: dict[str, str] | None = Field(default=None, description="Metadata dictionary")
    scores: list[float] = Field(..., description="List of scores")
'''

        assert_same_class(generated_class, expected_source=expected_code)
        assert issubclass(generated_class, StructuredContent)

    def test_choices_generation(self):
        """Test generation with inline choices (Literal type)."""
        structure_blueprint = {
            "name": ConceptStructureBlueprint(description="Product name", type=ConceptStructureBlueprintFieldType.TEXT, required=False),
            "category": ConceptStructureBlueprint(
                description="Product category", choices=["electronics", "clothing", "food", "books"], required=True
            ),
            "size": ConceptStructureBlueprint(description="Size of the product", choices=["XS", "S", "M", "L", "XL"], required=False),
        }

        generated_class = StructureGenerator().generate_from_structure_blueprint(class_name="Product", structure_blueprint=structure_blueprint)

        expected_code = '''\
class Product(StructuredContent):
    """Generated Product class"""

    name: str | None = Field(default=None, description="Product name")
    category: Literal["electronics", "clothing", "food", "books"] = Field(..., description="Product category")
    size: Literal["XS", "S", "M", "L", "XL"] | None = Field(default=None, description="Size of the product")
'''

        assert_same_class(generated_class, expected_source=expected_code)
        assert issubclass(generated_class, StructuredContent)

    def test_typed_choices_generation(self):
        """Test generation with choices paired with explicit integer and number types."""
        structure_blueprint = {
            "status": ConceptStructureBlueprint(
                description="Order status",
                choices=["pending", "processing", "shipped", "delivered"],
                required=True,
            ),
            "story_points": ConceptStructureBlueprint(
                description="Fibonacci story points",
                type=ConceptStructureBlueprintFieldType.INTEGER,
                choices=["1", "3", "5", "8", "13"],
                required=True,
            ),
            "price_tier": ConceptStructureBlueprint(
                description="Price tier multiplier",
                type=ConceptStructureBlueprintFieldType.NUMBER,
                choices=["0.25", "0.5", "1", "2", "5"],
                required=False,
            ),
        }

        generated_class = StructureGenerator().generate_from_structure_blueprint(class_name="Order", structure_blueprint=structure_blueprint)

        expected_code = '''\
class Order(StructuredContent):
    """Generated Order class"""

    status: Literal["pending", "processing", "shipped", "delivered"] = Field(..., description="Order status")
    story_points: Literal["1", "3", "5", "8", "13"] = Field(..., description="Fibonacci story points")
    price_tier: Literal["0.25", "0.5", "1", "2", "5"] | None = Field(default=None, description="Price tier multiplier")
'''

        assert_same_class(generated_class, expected_source=expected_code)
        assert issubclass(generated_class, StructuredContent)

    def test_empty_structure(self):
        """Test generation of structure with no fields."""
        structure_blueprint: dict[str, ConceptStructureBlueprint] = {}

        generated_class = StructureGenerator().generate_from_structure_blueprint(class_name="EmptyModel", structure_blueprint=structure_blueprint)

        expected_code = '''\
class EmptyModel(StructuredContent):
    """Generated EmptyModel class"""

'''

        assert_same_class(generated_class, expected_source=expected_code)
        assert issubclass(generated_class, StructuredContent)

    def test_all_field_types(self):
        """Test that all field types are properly handled."""
        structure_blueprint = {
            "text_field": ConceptStructureBlueprint(description="Text field", type=ConceptStructureBlueprintFieldType.TEXT, required=False),
            "number_field": ConceptStructureBlueprint(description="Number field", type=ConceptStructureBlueprintFieldType.NUMBER, required=False),
            "integer_field": ConceptStructureBlueprint(description="Integer field", type=ConceptStructureBlueprintFieldType.INTEGER, required=False),
            "boolean_field": ConceptStructureBlueprint(description="Boolean field", type=ConceptStructureBlueprintFieldType.BOOLEAN, required=False),
            "list_field": ConceptStructureBlueprint(
                description="List field",
                type=ConceptStructureBlueprintFieldType.LIST,
                item_type="text",
                required=False,
            ),
            "dict_field": ConceptStructureBlueprint(
                description="Dict field",
                type=ConceptStructureBlueprintFieldType.DICT,
                key_type="text",
                value_type="integer",
                required=False,
            ),
        }

        generated_class = StructureGenerator().generate_from_structure_blueprint(
            class_name="TypeMappingTest", structure_blueprint=structure_blueprint
        )

        expected_code = '''\
class TypeMappingTest(StructuredContent):
    """Generated TypeMappingTest class"""

    text_field: str | None = Field(default=None, description="Text field")
    number_field: float | None = Field(default=None, description="Number field")
    integer_field: int | None = Field(default=None, description="Integer field")
    boolean_field: bool | None = Field(default=None, description="Boolean field")
    list_field: list[str] | None = Field(default=None, description="List field")
    dict_field: dict[str, int] | None = Field(default=None, description="Dict field")
'''

        assert_same_class(generated_class, expected_source=expected_code)
        assert issubclass(generated_class, StructuredContent)

    @pytest.mark.parametrize(
        ("field_type", "annotation", "schema_format"),
        [
            pytest.param(ConceptStructureBlueprintFieldType.DATE, date, "date", id="date-is-a-calendar-date"),
            pytest.param(ConceptStructureBlueprintFieldType.DATETIME, datetime, "date-time", id="datetime-is-a-timestamp"),
            pytest.param(ConceptStructureBlueprintFieldType.TIME, time, "time", id="time-is-a-time-of-day"),
        ],
    )
    def test_temporal_field_maps_to_its_python_type_and_schema_format(
        self, field_type: ConceptStructureBlueprintFieldType, annotation: type, schema_format: str
    ):
        """A `date`, `datetime` or `time` field is annotated with the matching `datetime` class and carries its JSON schema format."""
        structure_blueprint = {
            "when": ConceptStructureBlueprint(description="A point in time", type=field_type, required=True),
        }

        generated_class = StructureGenerator().generate_from_structure_blueprint(
            class_name="TemporalFieldTest", structure_blueprint=structure_blueprint
        )

        assert cast("type[StructuredContent]", generated_class).model_fields["when"].annotation is annotation
        assert cast("type[StructuredContent]", generated_class).model_json_schema()["properties"]["when"]["format"] == schema_format

    @pytest.mark.parametrize(
        ("item_type", "annotation"),
        [
            pytest.param("date", list[date], id="list-of-date"),
            pytest.param("datetime", list[datetime], id="list-of-datetime"),
        ],
    )
    def test_list_of_temporal_field_maps_to_a_list_of_its_python_type(self, item_type: str, annotation: object):
        """A list whose items are `date` or `datetime` is annotated as a list of the matching `datetime` class."""
        structure_blueprint = {
            "moments": ConceptStructureBlueprint(
                description="Moments", type=ConceptStructureBlueprintFieldType.LIST, item_type=item_type, required=True
            ),
        }

        generated_class = StructureGenerator().generate_from_structure_blueprint(
            class_name="TemporalListTest", structure_blueprint=structure_blueprint
        )

        assert cast("type[StructuredContent]", generated_class).model_fields["moments"].annotation == annotation
        assert issubclass(cast("type[StructuredContent]", generated_class), StructuredContent)

    @pytest.mark.parametrize(
        "field_blueprint",
        [
            pytest.param(
                ConceptStructureBlueprint(description="Issue date", type=ConceptStructureBlueprintFieldType.DATE, default_value=date(2026, 7, 7)),
                id="date",
            ),
            pytest.param(
                ConceptStructureBlueprint(
                    description="Record timestamp",
                    type=ConceptStructureBlueprintFieldType.DATETIME,
                    default_value=datetime(2026, 7, 7, 15, 40, tzinfo=timezone(timedelta(hours=2))),
                ),
                id="datetime-with-an-offset",
            ),
            pytest.param(
                ConceptStructureBlueprint(description="Start time", type=ConceptStructureBlueprintFieldType.TIME, default_value=time(9, 30, 15)),
                id="time",
            ),
            pytest.param(
                ConceptStructureBlueprint(
                    description="Log timestamps",
                    type=ConceptStructureBlueprintFieldType.LIST,
                    item_type="datetime",
                    default_value=[datetime(2026, 7, 7, 15, 40, tzinfo=timezone(timedelta(hours=2)))],
                ),
                id="list-of-datetime",
            ),
            pytest.param(
                ConceptStructureBlueprint(
                    description="Deadlines",
                    type=ConceptStructureBlueprintFieldType.DICT,
                    key_type="str",
                    value_type="date",
                    default_value={"ship": date(2026, 7, 7)},
                ),
                id="dict-of-date",
            ),
        ],
    )
    def test_temporal_default_round_trips(self, field_blueprint: ConceptStructureBlueprint):
        """A temporal default, alone or inside a list or a dict, is the field's default as given."""
        generated_class = StructureGenerator().generate_from_structure_blueprint(
            class_name="TemporalDefaultTest", structure_blueprint={"when": field_blueprint}
        )

        assert cast("type[StructuredContent]", generated_class).model_fields["when"].default == field_blueprint.default_value

    def test_default_values(self):
        """Test fields with default values."""
        structure_blueprint = {
            "name": ConceptStructureBlueprint(
                description="Person name",
                type=ConceptStructureBlueprintFieldType.TEXT,
                required=False,
                default_value="Anonymous",
            ),
            "age": ConceptStructureBlueprint(
                description="Person age",
                type=ConceptStructureBlueprintFieldType.INTEGER,
                required=False,
                default_value=0,
            ),
            "active": ConceptStructureBlueprint(
                description="Is active",
                type=ConceptStructureBlueprintFieldType.BOOLEAN,
                required=False,
                default_value=True,
            ),
        }

        generated_class = StructureGenerator().generate_from_structure_blueprint(
            class_name="PersonWithDefaults", structure_blueprint=structure_blueprint
        )

        expected_code = '''\
class PersonWithDefaults(StructuredContent):
    """Generated PersonWithDefaults class"""

    name: str = Field(default="Anonymous", description="Person name")
    age: int = Field(default=0, description="Person age")
    active: bool = Field(default=True, description="Is active")
'''

        assert_same_class(generated_class, expected_source=expected_code)
        assert issubclass(generated_class, StructuredContent)

    @pytest.mark.parametrize(
        "default_value",
        [
            pytest.param('Example: "quoted text"', id="quotes"),
            pytest.param(r"C:\Program Files\App", id="backslashes"),
        ],
    )
    def test_string_default_reads_back_exactly(self, default_value: str):
        """A string default holding quotes or backslashes is the field's default, character for character."""
        structure_blueprint = {
            "path": ConceptStructureBlueprint(
                description="Default path",
                type=ConceptStructureBlueprintFieldType.TEXT,
                required=False,
                default_value=default_value,
            ),
        }

        generated_class = StructureGenerator().generate_from_structure_blueprint(class_name="DefaultPath", structure_blueprint=structure_blueprint)

        assert cast("type[StructuredContent]", generated_class).model_fields["path"].default == default_value
        assert cast("type[StructuredContent]", generated_class)().model_dump()["path"] == default_value

    def test_nested_list_types(self):
        """Test nested list types with different item types."""
        structure_blueprint = {
            "text_list": ConceptStructureBlueprint(
                description="List of text items",
                type=ConceptStructureBlueprintFieldType.LIST,
                item_type="text",
                required=False,
            ),
            "number_list": ConceptStructureBlueprint(
                description="List of numbers",
                type=ConceptStructureBlueprintFieldType.LIST,
                item_type="number",
                required=True,
            ),
            "integer_list": ConceptStructureBlueprint(
                description="List of integers",
                type=ConceptStructureBlueprintFieldType.LIST,
                item_type="integer",
                required=False,
            ),
        }

        generated_class = StructureGenerator().generate_from_structure_blueprint(class_name="ListTypesModel", structure_blueprint=structure_blueprint)

        expected_code = '''\
class ListTypesModel(StructuredContent):
    """Generated ListTypesModel class"""

    text_list: list[str] | None = Field(default=None, description="List of text items")
    number_list: list[float] = Field(..., description="List of numbers")
    integer_list: list[int] | None = Field(default=None, description="List of integers")
'''

        assert_same_class(generated_class, expected_source=expected_code)
        assert issubclass(generated_class, StructuredContent)

    def test_nested_dict_types(self):
        """Test nested dict types with different key/value combinations."""
        structure_blueprint = {
            "string_to_string": ConceptStructureBlueprint(
                description="String to string mapping",
                type=ConceptStructureBlueprintFieldType.DICT,
                key_type="text",
                value_type="text",
                required=False,
            ),
            "string_to_number": ConceptStructureBlueprint(
                description="String to number mapping",
                type=ConceptStructureBlueprintFieldType.DICT,
                key_type="text",
                value_type="number",
                required=True,
            ),
            "string_to_integer": ConceptStructureBlueprint(
                description="String to integer mapping",
                type=ConceptStructureBlueprintFieldType.DICT,
                key_type="text",
                value_type="integer",
                required=False,
            ),
        }

        generated_class = StructureGenerator().generate_from_structure_blueprint(class_name="DictTypesModel", structure_blueprint=structure_blueprint)

        expected_code = '''\
class DictTypesModel(StructuredContent):
    """Generated DictTypesModel class"""

    string_to_string: dict[str, str] | None = Field(default=None, description="String to string mapping")
    string_to_number: dict[str, float] = Field(..., description="String to number mapping")
    string_to_integer: dict[str, int] | None = Field(default=None, description="String to integer mapping")
'''

        assert_same_class(generated_class, expected_source=expected_code)
        assert issubclass(generated_class, StructuredContent)

    def test_mixed_complexity_structure(self):
        """Test a structure with mixed complexity - simple and complex types together."""
        structure_blueprint = {
            "id": ConceptStructureBlueprint(description="Unique identifier", type=ConceptStructureBlueprintFieldType.INTEGER, required=True),
            "name": ConceptStructureBlueprint(description="Display name", type=ConceptStructureBlueprintFieldType.TEXT, required=True),
            "tags": ConceptStructureBlueprint(
                description="Associated tags",
                type=ConceptStructureBlueprintFieldType.LIST,
                item_type="text",
                required=False,
            ),
            "metadata": ConceptStructureBlueprint(
                description="Additional metadata",
                type=ConceptStructureBlueprintFieldType.DICT,
                key_type="text",
                value_type="text",
                required=False,
            ),
            "active": ConceptStructureBlueprint(
                description="Whether item is active",
                type=ConceptStructureBlueprintFieldType.BOOLEAN,
                required=False,
                default_value=True,
            ),
            "priority": ConceptStructureBlueprint(
                description="Priority level",
                choices=["low", "medium", "high", "urgent"],
                required=False,
                default_value="medium",
            ),
        }

        generated_class = StructureGenerator().generate_from_structure_blueprint(class_name="ComplexItem", structure_blueprint=structure_blueprint)

        expected_code = '''\
class ComplexItem(StructuredContent):
    """Generated ComplexItem class"""

    id: int = Field(..., description="Unique identifier")
    name: str = Field(..., description="Display name")
    tags: list[str] | None = Field(default=None, description="Associated tags")
    metadata: dict[str, str] | None = Field(default=None, description="Additional metadata")
    active: bool = Field(default=True, description="Whether item is active")
    priority: Literal["low", "medium", "high", "urgent"] = Field(default="medium", description="Priority level")
'''

        assert_same_class(generated_class, expected_source=expected_code)
        assert issubclass(generated_class, StructuredContent)

    def test_mixed_structure_blueprint_normalization(self):
        """Test that mixed structure blueprints (strings and ConceptStructureBlueprint objects) are properly normalized."""
        # Create a mixed structure blueprint similar to what would come from TOML parsing
        mixed_structure_blueprint: dict[str, str | ConceptStructureBlueprint] = {
            "name": "The name of the person",  # Simple string definition
            "age": ConceptStructureBlueprint(description="The age of the person", type=ConceptStructureBlueprintFieldType.NUMBER, required=True),
            "birthdate": ConceptStructureBlueprint(
                description="The birthdate of the person",
                type=ConceptStructureBlueprintFieldType.DATE,
                required=True,
            ),
        }

        normalized_structure = normalize_structure_blueprint(mixed_structure_blueprint)

        generated_class = StructureGenerator().generate_from_structure_blueprint(class_name="PersonInfo", structure_blueprint=normalized_structure)

        expected_code = '''\
class PersonInfo(StructuredContent):
    """Generated PersonInfo class"""

    name: str = Field(..., description="The name of the person")
    age: float = Field(..., description="The age of the person")
    birthdate: date = Field(..., description="The birthdate of the person")
'''

        assert_same_class(generated_class, expected_source=expected_code)
        assert issubclass(generated_class, StructuredContent)

        # Verify that the string was properly converted to ConceptStructureBlueprint
        assert isinstance(normalized_structure["name"], ConceptStructureBlueprint)
        assert normalized_structure["name"].description == "The name of the person"
        assert normalized_structure["name"].type == ConceptStructureBlueprintFieldType.TEXT
        assert normalized_structure["name"].required

    @pytest.mark.parametrize(
        ("base_class", "class_name", "structure_blueprint", "expected_code", "instance_kwargs"),
        [
            pytest.param(
                TextContent,
                "Question",
                {
                    "author": ConceptStructureBlueprint(
                        description="The author of the question", type=ConceptStructureBlueprintFieldType.TEXT, required=False
                    )
                },
                '''\
class Question(TextContent):
    """Generated Question class"""

    author: str | None = Field(default=None, description="The author of the question")
''',
                {"text": "Sample text", "author": "John Doe"},
                id="text",
            ),
            pytest.param(
                ImageContent,
                "TableScreenshot",
                {
                    "table_name": ConceptStructureBlueprint(
                        description="Name of the table in the screenshot", type=ConceptStructureBlueprintFieldType.TEXT, required=False
                    ),
                    "row_count": ConceptStructureBlueprint(
                        description="Number of rows in the table", type=ConceptStructureBlueprintFieldType.INTEGER, required=False
                    ),
                },
                '''\
class TableScreenshot(ImageContent):
    """Generated TableScreenshot class"""

    table_name: str | None = Field(default=None, description="Name of the table in the screenshot")
    row_count: int | None = Field(default=None, description="Number of rows in the table")
''',
                {"url": "https://mock.invalid/table.png", "table_name": "Sales", "row_count": 12},
                id="image",
            ),
            pytest.param(
                NumberContent,
                "Temperature",
                {"unit": ConceptStructureBlueprint(description="Unit of measurement", type=ConceptStructureBlueprintFieldType.TEXT, required=False)},
                '''\
class Temperature(NumberContent):
    """Generated Temperature class"""

    unit: str | None = Field(default=None, description="Unit of measurement")
''',
                {"number": 21.5, "unit": "celsius"},
                id="number",
            ),
            pytest.param(
                JSONContent,
                "ConfigData",
                {
                    "schema_version": ConceptStructureBlueprint(
                        description="Version of the schema", type=ConceptStructureBlueprintFieldType.TEXT, required=False
                    )
                },
                '''\
class ConfigData(JSONContent):
    """Generated ConfigData class"""

    schema_version: str | None = Field(default=None, description="Version of the schema")
''',
                {"json_obj": {"key": "value"}, "schema_version": "1.0"},
                id="json",
            ),
            pytest.param(
                DocumentContent,
                "Invoice",
                {
                    "document_type": ConceptStructureBlueprint(
                        description="Type of document", type=ConceptStructureBlueprintFieldType.TEXT, required=False
                    )
                },
                '''\
class Invoice(DocumentContent):
    """Generated Invoice class"""

    document_type: str | None = Field(default=None, description="Type of document")
''',
                {"url": "https://mock.invalid/invoice.pdf", "document_type": "invoice"},
                id="document",
            ),
        ],
    )
    def test_inheritance_from_a_native_content_class(
        self,
        base_class: type[StuffContent],
        class_name: str,
        structure_blueprint: dict[str, ConceptStructureBlueprint],
        expected_code: str,
        instance_kwargs: dict[str, Any],
    ):
        """A structure built on a native content class subclasses it, adds its own fields, and takes the base's fields and its own together."""
        generated_class = StructureGenerator().generate_from_structure_blueprint(
            class_name=class_name,
            structure_blueprint=structure_blueprint,
            base_class_name=base_class.__name__,
        )

        assert_same_class(generated_class, expected_source=expected_code)
        assert issubclass(generated_class, base_class)

        instance = generated_class(**instance_kwargs)
        for field_name, value in instance_kwargs.items():
            assert getattr(instance, field_name) == value

    def test_inheritance_with_empty_structure(self):
        """Test generating a class with no additional fields that just inherits from a base class."""
        structure_blueprint: dict[str, ConceptStructureBlueprint] = {}

        generator = StructureGenerator()
        generated_class = generator.generate_from_structure_blueprint(
            class_name="EnhancedText",
            structure_blueprint=structure_blueprint,
            base_class_name="TextContent",
        )

        expected_code = '''\
class EnhancedText(TextContent):
    """Generated EnhancedText class"""

'''

        assert_same_class(generated_class, expected_source=expected_code)

        # Verify the generated class is valid
        assert issubclass(generated_class, TextContent)
        assert issubclass(generated_class, StuffContent)

        # Test instantiation works (TextContent requires 'text' field)
        instance = generated_class(text="Sample text")  # pyright: ignore[reportCallIssue]
        assert instance is not None

    @pytest.mark.parametrize(
        ("registered_class", "finding"),
        [
            pytest.param(None, "not found in native classes or class registry", id="unregistered"),
            pytest.param(ConceptStructureBlueprint, "does not inherit from StuffContent", id="not-a-content-class"),
        ],
    )
    def test_a_base_class_that_is_not_a_registered_content_class_is_refused(self, mocker: MockerFixture, registered_class: type | None, finding: str):
        """A base the registry lacks, or one that is no content class, refuses the build, the cause naming why."""
        base_class_name = "SomeBase"
        class_registry = mocker.patch("pipelex.core.concepts.structure_generation.generator.get_class_registry").return_value
        class_registry.get_class.return_value = registered_class
        with pytest.raises(ConceptStructureGeneratorError) as exc_info:
            StructureGenerator().generate_from_structure_blueprint(class_name="Orphan", structure_blueprint={}, base_class_name=base_class_name)

        cause = exc_info.value.__cause__
        assert isinstance(cause, ConceptStructureValidationError)
        assert finding in str(cause)

    def test_a_forward_reference_ignores_the_namespace_its_base_was_defined_in(self, mocker: MockerFixture):
        """A base defined in a function whose locals hold a class named like the reference does not bind it."""
        base_class = _make_base_beside_a_local_class_named_like_a_reference()
        class_registry = mocker.patch("pipelex.core.concepts.structure_generation.generator.get_class_registry").return_value
        class_registry.get_class.return_value = base_class
        structure_blueprint = {
            "part": ConceptStructureBlueprint(description="The part", type=ConceptStructureBlueprintFieldType.CONCEPT, concept_ref="d.P"),
        }

        generated_class = StructureGenerator().generate_from_structure_blueprint(
            class_name="Assembly", structure_blueprint=structure_blueprint, base_class_name="LocalBase"
        )

        assert not generated_class.__pydantic_complete__
        real_part_class = create_model("d__P", __base__=StructuredContent, label=(str, ...))
        generated_class.model_rebuild(_types_namespace={"d__P": real_part_class})
        assert generated_class.model_fields["part"].annotation == Optional[real_part_class]  # ruff: ignore[non-pep604-annotation-optional]
