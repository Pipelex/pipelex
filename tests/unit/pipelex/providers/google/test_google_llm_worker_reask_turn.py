"""The second request the Google worker sends when a structured answer fails validation.

Gemini 3.5 and later refuse a request whose last turn is the model's, with an HTTP 400, so the re-ask has to come from the user.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from pydantic import BaseModel

from tests.helpers.google_structured_request import GENAI_STRUCTURE_METHODS
from tests.helpers.structured_transport import generate_with_google_over_http

if TYPE_CHECKING:
    from pytest_mock import MockerFixture

    from pipelex.cogt.llm.structured_output import StructureMethod


class _Basket(BaseModel):
    pears: int


@pytest.mark.asyncio(loop_scope="class")
class TestGoogleLLMWorkerReaskTurn:
    @pytest.mark.parametrize("structure_method", GENAI_STRUCTURE_METHODS)
    async def test_an_invalid_answer_is_asked_again_from_the_user(self, mocker: MockerFixture, structure_method: StructureMethod) -> None:
        generated, bodies = await generate_with_google_over_http(
            mocker, structure_method=structure_method, schema=_Basket, answers=[{"pears": "several"}, {"pears": 2}]
        )

        assert generated.model_dump() == {"pears": 2}
        assert len(bodies) == 2
        last_turn = bodies[1]["contents"][-1]
        assert last_turn["role"] == "user"
        assert "valid integer" in json.dumps(last_turn)
