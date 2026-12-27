from __future__ import annotations

import re
from typing import Any

import pytest
from instructor.v2.core.response_model import prepare_response_model
from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model

from pipelex.cogt.llm.provider_schema_name import (
    MAX_PROVIDER_SCHEMA_NAME_LENGTH,
    provider_schema_class,
    provider_schema_name,
    restore_schema_class_name,
    strictly_validated_class,
)
from pipelex.core.concepts.contract_fact_projection import constrained_annotation
from pipelex.language.contract_facts import ContractFactKey, ValueFormat
from pipelex.providers.openai.openai_strict_schema import openai_strict_schema_class
from pipelex.tools.typing.pydantic_utils import validation_error_locations

_URI_TEXT: Any = constrained_annotation(annotation=str, facts={ContractFactKey.FORMAT: ValueFormat.URI})

_LONG_NAME = "legal_tools_Contract_review_of_supplier_agreements__AgreementsWithTheirAppendix"


class _Page(BaseModel):
    """A page to visit."""

    homepage: _URI_TEXT = Field(description="The page's address")  # pyright: ignore[reportInvalidTypeForm]


class _Node(BaseModel):
    """A class whose JSON schema has no title at its root, since it refers to itself."""

    children: list[_Node]


def _generated_title(page_class: type) -> str:
    return f"The page {page_class.__name__}"


# The ways a class written in Python states its title, none of which is a name to send.
_OWN_TITLES = [
    pytest.param(ConfigDict(title="A page"), id="title"),
    pytest.param(ConfigDict(title="T" * (MAX_PROVIDER_SCHEMA_NAME_LENGTH + 1)), id="long-title"),
    pytest.param(ConfigDict(model_title_generator=_generated_title), id="generated-title"),
]


def _page_class(*, name: str, model_config: ConfigDict | None = None) -> type[BaseModel]:
    namespace: dict[str, Any] = {"__module__": __name__, "__doc__": _Page.__doc__}
    if model_config is not None:
        namespace["model_config"] = model_config
    return type(name, (_Page,), namespace)


def _long_named_class(*, title: str | None = None) -> type[BaseModel]:
    return _page_class(name=_LONG_NAME, model_config=None if title is None else ConfigDict(title=title))


class TestProviderSchemaName:
    @pytest.mark.parametrize("length", [1, MAX_PROVIDER_SCHEMA_NAME_LENGTH])
    def test_a_name_within_the_limit_is_kept(self, length: int) -> None:
        assert provider_schema_name(class_name="N" * length) == "N" * length

    def test_a_long_name_is_its_beginning_and_a_hash_that_no_process_changes(self) -> None:
        # Written out, so that a name changing from one process or one release to the next is seen here
        assert provider_schema_name(class_name=_LONG_NAME) == "legal_tools_Contract_review_of_supplier_agreements__Agr_5e64caaa"
        assert len(provider_schema_name(class_name="N" * (MAX_PROVIDER_SCHEMA_NAME_LENGTH + 1))) == MAX_PROVIDER_SCHEMA_NAME_LENGTH

    def test_long_names_sharing_a_beginning_stay_distinct(self) -> None:
        names = [_LONG_NAME, f"{_LONG_NAME}s", f"{_LONG_NAME[:-1]}X"]
        assert len({provider_schema_name(class_name=name) for name in names}) == len(names)

    def test_a_shortened_name_holds_only_characters_the_providers_accept(self) -> None:
        shortened = provider_schema_name(class_name=f"Résumé[{_LONG_NAME}]")
        assert re.fullmatch(r"[a-zA-Z0-9_-]+", shortened)

    def test_a_class_named_within_the_limit_is_handed_over_as_it_is(self) -> None:
        assert provider_schema_class(schema=_Page) is _Page

    @pytest.mark.parametrize("title", [None, _LONG_NAME, "A page"])
    def test_only_the_name_of_the_sent_schema_changes(self, title: str | None) -> None:
        schema = _long_named_class(title=title)
        own_json_schema = schema.model_json_schema()

        sent_class = provider_schema_class(schema=schema)

        sent_name = provider_schema_name(class_name=_LONG_NAME)
        assert issubclass(sent_class, schema)
        assert sent_class.__name__ == sent_name
        assert sent_class.model_json_schema() == {**own_json_schema, "title": sent_name}
        assert schema.__name__ == _LONG_NAME
        assert schema.model_json_schema() == own_json_schema

    @pytest.mark.parametrize("title", [None, "A page"])
    def test_the_answer_takes_the_name_of_its_class_back(self, title: str | None) -> None:
        schema = _long_named_class(title=title)
        prepared_class = prepare_response_model(provider_schema_class(schema=schema))
        assert prepared_class is not None
        parsed = prepared_class.model_validate({"homepage": "https://example.org"})
        assert type(parsed).__name__ == provider_schema_name(class_name=_LONG_NAME)

        answer = restore_schema_class_name(answer=parsed, schema=schema)

        assert answer is parsed
        assert isinstance(answer, schema)
        assert type(answer).__name__ == _LONG_NAME
        assert type(answer).__qualname__ == schema.__qualname__
        assert type(answer).__module__ == schema.__module__
        assert type(answer).model_json_schema() == schema.model_json_schema()

    @pytest.mark.parametrize("class_name", ["Page", _LONG_NAME])
    @pytest.mark.parametrize("model_config", _OWN_TITLES)
    def test_a_title_of_its_own_is_not_sent_and_is_kept_by_the_answer(self, model_config: ConfigDict, class_name: str) -> None:
        schema = _page_class(name=class_name, model_config=model_config)
        own_json_schema = schema.model_json_schema()
        assert own_json_schema["title"] != class_name

        prepared_class = prepare_response_model(provider_schema_class(schema=schema))

        assert prepared_class is not None
        sent_name = provider_schema_name(class_name=class_name)
        assert prepared_class.__name__ == sent_name
        assert prepared_class.model_json_schema() == {**own_json_schema, "title": sent_name}
        answer = restore_schema_class_name(answer=prepared_class.model_validate({"homepage": "https://example.org"}), schema=schema)
        assert type(answer).__name__ == class_name
        assert type(answer).model_json_schema() == own_json_schema == schema.model_json_schema()

    def test_a_class_referring_to_itself_is_sent_under_its_name(self) -> None:
        assert "title" not in _Node.model_json_schema()

        sent_class = provider_schema_class(schema=_Node)

        assert sent_class.__name__ == sent_class.model_json_schema()["title"] == "_Node"
        answer = restore_schema_class_name(answer=sent_class.model_validate({"children": [{"children": []}]}), schema=_Node)
        assert type(answer).model_json_schema() == _Node.model_json_schema()

    @pytest.mark.parametrize("title", [None, "A page"])
    def test_a_refused_answer_is_still_located_by_its_class(self, title: str | None) -> None:
        schema = _long_named_class(title=title)
        prepared_class = prepare_response_model(provider_schema_class(schema=schema))
        assert prepared_class is not None

        with pytest.raises(ValidationError) as exc_info:
            prepared_class.model_validate({})

        assert validation_error_locations(validation_error=exc_info.value, validated_type=schema) == ["homepage"]

    def test_it_composes_with_the_strict_schema_of_openai(self) -> None:
        schema = _long_named_class()
        assert schema.model_json_schema()["properties"]["homepage"]["format"] == "uri"

        sent_class = provider_schema_class(schema=openai_strict_schema_class(schema=schema))

        sent_schema = sent_class.model_json_schema()
        assert sent_class.__name__ == sent_schema["title"] == provider_schema_name(class_name=_LONG_NAME)
        assert "format" not in sent_schema["properties"]["homepage"]
        assert isinstance(sent_class.model_validate({"homepage": "https://example.org"}), schema)
        with pytest.raises(ValidationError, match="is not well-formed as uri"):
            sent_class.model_validate({"homepage": "example dot org"})

    def test_json_is_validated_strictly_until_the_answer_leaves_the_worker(self) -> None:
        schema = create_model("Box", count=(int, ...))
        prepared_class = prepare_response_model(strictly_validated_class(schema=schema))
        assert prepared_class is not None
        assert prepared_class.model_json_schema() == schema.model_json_schema()

        with pytest.raises(ValidationError, match="Input should be a valid integer"):
            prepared_class.model_validate_json('{"count": "2"}', strict=False)
        parsed = prepared_class.model_validate_json('{"count": 2}', strict=False)

        answer = restore_schema_class_name(answer=parsed, schema=schema)
        assert isinstance(answer, schema)
        assert type(answer).model_validate_json('{"count": "2"}') == schema.model_validate_json('{"count": "2"}')
