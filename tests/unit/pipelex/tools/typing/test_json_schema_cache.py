import gc
import weakref

import pydantic.main as pydantic_main
from pydantic import BaseModel, create_model
from pydantic.json_schema import GenerateJsonSchema
from pytest_mock import MockerFixture

from pipelex.core.stuffs.stored_value_content import generation_schema
from pipelex.core.stuffs.text_content import TextContent
from pipelex.tools.typing.json_schema_cache import json_schema_of, kept_json_schema_count


class _Person(BaseModel):
    name: str
    age: int | None = None


class _SortedKeysGenerator(GenerateJsonSchema):
    pass


class TestJsonSchemaCache:
    def test_a_second_request_reuses_the_generated_schema(self, mocker: MockerFixture) -> None:
        """The schema is pydantic's, generated once for the class."""
        model_class = create_model("CachedPerson", name=(str, ...))
        schema_spy = mocker.spy(pydantic_main, "model_json_schema")
        assert json_schema_of(model_class=model_class) == model_class.model_json_schema()
        assert json_schema_of(model_class=model_class) == model_class.model_json_schema()
        # Two by the cache's first request and the two direct calls; the cache's second request generated nothing.
        assert schema_spy.call_count == 3

    def test_each_caller_gets_its_own_copy(self) -> None:
        """Changing a schema handed out changes nothing kept."""
        first = json_schema_of(model_class=_Person)
        first["title"] = "Changed"
        first["properties"]["name"]["type"] = "integer"
        second = json_schema_of(model_class=_Person)
        assert second == _Person.model_json_schema()

    def test_the_generator_is_part_of_the_key(self) -> None:
        """A schema asked with another generator is generated and kept beside the default one."""
        json_schema_of(model_class=_Person)
        json_schema_of(model_class=_Person, schema_generator=_SortedKeysGenerator)
        assert kept_json_schema_count(model_class=_Person) >= 2

    def test_the_generation_schema_scope_gets_its_own_schema(self) -> None:
        """A stored-value content's schema differs under `generation_schema()`, and each is kept under its own key."""
        outside = json_schema_of(model_class=TextContent)
        with generation_schema():
            inside = json_schema_of(model_class=TextContent)
            assert inside == TextContent.model_json_schema()
        assert outside == TextContent.model_json_schema()
        assert inside != outside

    def test_a_rebuilt_class_has_its_schema_generated_again(self, mocker: MockerFixture) -> None:
        """A class rebuilt since has another core schema, so the kept schema is not used for it."""
        model_class = create_model("RebuiltPerson", name=(str, ...))
        json_schema_of(model_class=model_class)
        model_class.model_rebuild(force=True)
        schema_spy = mocker.spy(pydantic_main, "model_json_schema")
        assert json_schema_of(model_class=model_class) == model_class.model_json_schema()
        assert schema_spy.call_count == 2

    def test_the_schemas_are_released_with_the_class(self) -> None:
        """The cache holds its classes weakly."""
        model_class = create_model("TransientPerson", name=(str, ...))
        json_schema_of(model_class=model_class)
        class_ref = weakref.ref(model_class)
        del model_class
        gc.collect()
        assert class_ref() is None
