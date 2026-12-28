import asyncio
from pathlib import Path
from typing import Any

import pytest
from pytest_mock import MockerFixture

from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.language import contract_facts
from pipelex.libraries.concepts_libraries import typed_by_crate_concepts
from pipelex.pipe_operators.func.pipe_func_execution_dtos import PipeFuncExecutionResponse
from pipelex.pipe_operators.func.pipe_func_execution_transport import (
    pipe_func_execution_result_from_response,
    store_large_values_of_sandbox_response,
)
from pipelex.pipe_run.exceptions import PipeJobError
from pipelex.system.job_metadata import JobMetadata, RunMetadata
from tests.helpers.pattern_search_clock import SEARCH_SECONDS, SearchClock, codes_ending_in_x
from tests.unit.pipelex.pipe_operators.pipe_func.sandbox_helpers import sandbox_hosted_request

_TICKETS_MTHDS = """\
domain = "tickets_demo"
description = "A step whose function writes tickets"

[concept.Ticket]
description = "A ticket"
[concept.Ticket.structure]
code = { type = "text", required = true, description = "The ticket's code", pattern = "^.*x$" }

[concept.TicketBatch]
description = "A batch of tickets"
[concept.TicketBatch.structure]
tickets = { type = "list", item_type = "concept", item_concept_ref = "tickets_demo.Ticket", required = true, description = "The tickets" }

[pipe.write_tickets]
type = "PipeFunc"
description = "Write the tickets through customer code"
inputs = { previous = "TicketBatch" }
output = "TicketBatch"
function_name = "ticket_funcs.write.write_tickets"
"""

_TICKETS_FUNC = """\
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.system.registries.func_registry import pipe_func


@pipe_func()
async def write_tickets(working_memory: WorkingMemory) -> StuffContent:
    return working_memory.get_stuff(name="previous").content
"""


def _batch_raw(*, name: str, codes: list[str]) -> dict[str, Any]:
    content = {"tickets": [{"code": code} for code in codes]}
    return {"stuff_code": f"code_{name}", "stuff_name": name, "concept": "tickets_demo.TicketBatch", "content": content}


class TestPipeFuncResponsePatternSearches:
    def test_the_values_of_a_functions_output_share_one_pattern_search_budget(self, tmp_path: Path, mocker: MockerFixture) -> None:
        """An output whose texts are each slow to search is refused once the output's shared budget is spent, and the
        inputs that come back beside it take nothing from that budget.
        """
        previous_codes = [f"previous_{code}" for code in codes_ending_in_x(count=60)]
        codes = codes_ending_in_x(count=60)

        def response_of(*, written: list[str]) -> PipeFuncExecutionResponse:
            root = {"previous": _batch_raw(name="previous", codes=previous_codes), "main_stuff": _batch_raw(name="main_stuff", codes=written)}
            return PipeFuncExecutionResponse(
                output_memory_raw={"root": root, "aliases": {}},
                function_module="ticket_funcs.write",
                function_qualname="write_tickets",
            )

        with sandbox_hosted_request(
            method_dir=tmp_path / "tickets_method",
            mthds=_TICKETS_MTHDS,
            function_source=_TICKETS_FUNC,
            pipe_code="tickets_demo.write_tickets",
            function_name="ticket_funcs.write.write_tickets",
            working_memory=WorkingMemoryFactory.make_empty(),
            job_metadata=JobMetadata(
                run_metadata=RunMetadata(storage_scope="org_abc/run", read_scope="org_abc", user_id="user", pipeline_run_id="run")
            ),
        ) as request:
            clock = SearchClock.install(mocker=mocker)
            mocker.patch.object(contract_facts, "PATTERN_INPUT_SEARCH_BUDGET_SECONDS", 4 * SEARCH_SECONDS)
            with typed_by_crate_concepts(crate=request.crate):
                content = pipe_func_execution_result_from_response(response_of(written=codes[:4])).content
                assert content.model_dump() == {"tickets": [{"code": code} for code in codes[:4]]}
                clock.searched_texts.clear()
                with pytest.raises(PipeJobError):
                    pipe_func_execution_result_from_response(response_of(written=codes))
                assert clock.searched_texts == codes[:4]
            clock.searched_texts.clear()
            with pytest.raises(PipeJobError):
                asyncio.run(store_large_values_of_sandbox_response(request=request, response=response_of(written=codes)))
            assert clock.searched_texts == codes[:4]
