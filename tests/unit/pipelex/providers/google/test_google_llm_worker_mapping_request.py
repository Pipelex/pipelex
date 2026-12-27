"""A structured output holding a mapping, in the request the Google worker sends and in the answer it accepts.

Gemini's older schema field takes no mapping: under JSON output the SDK refuses the request, and under tool calling the
mapping is dropped from the declaration and comes back empty, with no error. The worker sends such a class as a JSON
Schema, in the newer field.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

import pytest
from instructor.core import Hooks
from pydantic import BaseModel

from pipelex.cogt.llm.structured_output import StructureMethod
from pipelex.core.stuffs.json_content import JSONContent
from pipelex.core.stuffs.stored_value_content import STORED_VALUE_REFERENCE_FIELDS, generation_schema
from pipelex.providers.google.google_exceptions import GoogleLLMWorkerError
from tests.helpers.completion_stop import make_text_llm_job
from tests.helpers.google_structured_request import GENAI_STRUCTURE_METHODS, make_response, make_structured_worker
from tests.helpers.instructor_test_utils import DummySchema, make_llm_job
from tests.helpers.structured_transport import HttpClients, StubTransport, make_google_worker

if TYPE_CHECKING:
    from pytest_mock import MockerFixture


class _Labels(BaseModel):
    kind: Literal["labels"]
    labels: dict[str, str]


class _OptionalLabels(BaseModel):
    labels: dict[str, str] | None = None


class _HoldsLabels(BaseModel):
    held: _Labels


class _Counts(BaseModel):
    counts: dict[str, int]


_LABELS: dict[str, Any] = {"kind": "labels", "labels": {"red": "rouge"}}


def _sent_schemas(*, config: Any, structure_method: StructureMethod) -> tuple[Any, Any]:
    """What the request states in the older schema field and in the newer one."""
    match structure_method:
        case StructureMethod.INSTRUCTOR_GENAI_TOOLS:
            declaration = config.tools[0].function_declarations[0]
            return declaration.parameters, declaration.parameters_json_schema
        case _:
            return config.response_schema, config.response_json_schema


def _has_open_node(json_schema: Any) -> bool:
    return "additionalProperties" in str(json_schema)


async def _generate_over_http(
    mocker: MockerFixture, *, structure_method: StructureMethod, schema: type[BaseModel], answers: list[dict[str, Any]]
) -> tuple[BaseModel, list[dict[str, Any]]]:
    """The object generated from the answers, given one per request, and the bodies of the requests sent."""
    remaining = iter(answers)
    transport = StubTransport(
        make_answer=lambda _body: make_response(structure_method=structure_method, schema_name=schema.__name__, payload=next(remaining)).model_dump(
            mode="json", by_alias=True, exclude_none=True
        )
    )
    llm_job = make_text_llm_job()
    llm_job.job_config.schema_reask_max_attempts = len(answers)
    async with transport.make_httpx_client() as httpx_client, transport.make_httpx2_client() as httpx2_client:
        worker = make_google_worker(mocker, structure_method, HttpClients(httpx_client=httpx_client, httpx2_client=httpx2_client))
        generated = await worker._gen_object(llm_job=llm_job, schema=schema)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
    return generated, transport.bodies


def _schema_in_body(*, body: dict[str, Any], structure_method: StructureMethod) -> tuple[Any, Any]:
    """What the HTTP body states in the older schema field and in the newer one."""
    match structure_method:
        case StructureMethod.INSTRUCTOR_GENAI_TOOLS:
            declaration = body["tools"][0]["functionDeclarations"][0]
            # The SDK writes this one under its Python name, which the API reads as well as the camel-case one
            return declaration.get("parameters"), declaration.get("parametersJsonSchema") or declaration.get("parameters_json_schema")
        case _:
            generation_config = body["generationConfig"]
            return generation_config.get("responseSchema"), generation_config.get("responseJsonSchema")


@pytest.mark.asyncio(loop_scope="class")
@pytest.mark.parametrize("structure_method", GENAI_STRUCTURE_METHODS)
class TestGoogleLLMWorkerMappingRequest:
    @pytest.mark.parametrize(
        ("schema", "payload"),
        [
            pytest.param(_Labels, _LABELS, id="required"),
            pytest.param(_OptionalLabels, {"labels": {"red": "rouge"}}, id="optional"),
            pytest.param(_HoldsLabels, {"held": _LABELS}, id="nested"),
            pytest.param(JSONContent, {"json_obj": {"city": "Paris", "tags": ["river"]}}, id="json"),
        ],
    )
    async def test_a_mapping_is_sent_as_a_json_schema_and_comes_back_filled(
        self, mocker: MockerFixture, structure_method: StructureMethod, schema: type[BaseModel], payload: dict[str, Any]
    ) -> None:
        captured: dict[str, Any] = {}
        worker = make_structured_worker(mocker, structure_method=structure_method, captured=captured, schema_name=schema.__name__, payload=payload)

        with generation_schema():
            result = await worker._gen_object(llm_job=make_llm_job(mocker), schema=schema)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        assert isinstance(result, schema)
        assert result.model_dump(exclude_none=True) == payload
        older_field, newer_field = _sent_schemas(config=captured["config"], structure_method=structure_method)
        assert older_field is None
        assert _has_open_node(newer_field)
        assert "const" not in str(newer_field)

    async def test_a_json_content_is_asked_for_its_value_alone(self, mocker: MockerFixture, structure_method: StructureMethod) -> None:
        captured: dict[str, Any] = {}
        worker = make_structured_worker(
            mocker, structure_method=structure_method, captured=captured, schema_name=JSONContent.__name__, payload={"json_obj": {"city": "Paris"}}
        )

        with generation_schema():
            await worker._gen_object(llm_job=make_llm_job(mocker), schema=JSONContent)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        _, newer_field = _sent_schemas(config=captured["config"], structure_method=structure_method)
        assert "json_obj" in newer_field["properties"]
        assert not newer_field["properties"].keys() & set(STORED_VALUE_REFERENCE_FIELDS)

    async def test_a_class_with_no_mapping_keeps_the_request_instructor_builds(
        self, mocker: MockerFixture, structure_method: StructureMethod
    ) -> None:
        captured: dict[str, Any] = {}
        worker = make_structured_worker(mocker, structure_method=structure_method, captured=captured)

        await worker._gen_object(llm_job=make_llm_job(mocker), schema=DummySchema)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        older_field, newer_field = _sent_schemas(config=captured["config"], structure_method=structure_method)
        assert older_field is not None
        assert newer_field is None

    async def test_the_sdk_sends_the_mapping_on_the_re_ask_too(self, mocker: MockerFixture, structure_method: StructureMethod) -> None:
        """Through the real SDK, whose own check is what refuses a mapping in the older field."""
        generated, bodies = await _generate_over_http(
            mocker,
            structure_method=structure_method,
            schema=_Counts,
            answers=[{"counts": {"pear": "several"}}, {"counts": {"pear": 2}}],
        )

        assert generated.model_dump() == {"counts": {"pear": 2}}
        assert len(bodies) == 2
        for body in bodies:
            older_field, newer_field = _schema_in_body(body=body, structure_method=structure_method)
            assert older_field is None
            assert newer_field["properties"]["counts"]["additionalProperties"] == {"type": "integer"}

    async def test_an_answer_to_a_request_that_was_not_changed_is_refused(self, mocker: MockerFixture, structure_method: StructureMethod) -> None:
        """An instructor that stops calling the hook brings the empty mapping back, which no other check would notice."""
        worker = make_structured_worker(
            mocker, structure_method=structure_method, captured={}, schema_name=_Labels.__name__, payload={"kind": "labels", "labels": {}}
        )
        mocker.patch.object(Hooks, "emit_completion_arguments")

        with pytest.raises(GoogleLLMWorkerError, match="_Labels"):
            await worker._gen_object(llm_job=make_llm_job(mocker), schema=_Labels)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

    async def test_the_request_is_dumped_as_it_is_sent(self, mocker: MockerFixture, structure_method: StructureMethod) -> None:
        captured: dict[str, Any] = {}
        worker = make_structured_worker(mocker, structure_method=structure_method, captured=captured, schema_name=_Labels.__name__, payload=_LABELS)
        dumped: list[Any] = []

        def record_dump(**kwargs: Any) -> None:
            _, newer_field = _sent_schemas(config=kwargs["config"], structure_method=structure_method)
            dumped.append(newer_field)

        mocker.patch("pipelex.providers.google.google_llm_worker.dump_kwargs", side_effect=record_dump)
        google_config = mocker.patch("pipelex.providers.google.google_llm_worker.get_config")
        google_config.return_value.inference.llm.instructor.is_dump_kwargs_enabled = True
        google_config.return_value.inference.llm.instructor.is_dump_response_enabled = False
        google_config.return_value.inference.llm.instructor.is_dump_error_enabled = False

        await worker._gen_object(llm_job=make_llm_job(mocker), schema=_Labels)  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]

        _, newer_field = _sent_schemas(config=captured["config"], structure_method=structure_method)
        assert newer_field is not None
        assert dumped == [newer_field]
