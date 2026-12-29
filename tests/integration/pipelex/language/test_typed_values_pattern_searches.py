from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
import pytest_asyncio

from pipelex.base_exceptions import PipelexError
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.pipes import pattern_search_budgets
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.errors.problem import ProblemView
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.interpreter_hub import clear_current_library, get_concept_library, get_current_library_id_or_none, get_library_manager
from pipelex.language import contract_facts
from pipelex.language.contract_facts import PatternSearchBudget, charging_pattern_searches_to
from pipelex.pipe_run.exceptions import PipeJobError
from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.pipeline.validate_bundle import validate_bundle
from pipelex.pipeline.validate_in_process import validate_bundles_in_process
from pipelex.runtime_bridge.primitives.hydration import hydrate_working_memory
from pipelex.runtime_bridge.primitives.memory_transport import LibraryMemoryTransport
from pipelex.runtime_hub import get_class_registry
from pipelex.system.pipe_run_mode import PipeRunMode
from tests.helpers.pattern_search_clock import SEARCH_SECONDS, SearchClock, codes_ending_in_x

if TYPE_CHECKING:
    from collections.abc import Generator

    from pytest_mock import MockerFixture

_BUDGETED_SEARCHES = 4
"""How many searches the budget under test pays for, fewer than the values a test gives it."""

_TICKETS_MTHDS = """
domain = "typed_values_test"
description = "Tickets whose codes follow a pattern"
main_pipe = "list_tickets"

[concept.Ticket]
description = "A ticket"

[concept.Ticket.structure]
code = { type = "text", description = "The ticket code", required = true, pattern = "^.*x$" }

[pipe.list_tickets]
type = "PipeCompose"
description = "List the tickets"
inputs = { tickets = "Ticket[]" }
output = "Text"
template = "$tickets"
"""


def _parallel_mthds(*, codes: list[str]) -> str:
    """A PipeParallel whose branches each write one code, combined into an output whose every field states a pattern."""
    names = [f"code_{index_code}" for index_code in range(len(codes))]
    fields = "\n".join(
        f'{name} = {{ type = "concept", concept_ref = "native.Text", description = "A code", required = true, pattern = "^.*x$" }}' for name in names
    )
    branches = ",\n".join(f'  {{ pipe = "write_{name}", result = "{name}" }}' for name in names)
    writers = "\n".join(
        f"""
[pipe.write_{name}]
type = "PipeCompose"
description = "Write a code"
output = "Text"
template = "{code}"
"""
        for name, code in zip(names, codes, strict=True)
    )
    return f"""
domain = "combined_codes_test"
description = "Codes written side by side"
main_pipe = "write_codes"

[concept.CodeSheet]
description = "A sheet of codes"

[concept.CodeSheet.structure]
{fields}

[pipe.write_codes]
type = "PipeParallel"
description = "Write every code"
output = "CodeSheet"
branches = [
{branches}
]
{writers}
"""


def _mocked_tickets_mthds(*, count: int) -> str:
    """A method whose validation builds `count` mock tickets for the output of a step not written yet."""
    return f"""
domain = "mocked_tickets_test"
description = "Tickets a step still to be written gives"
main_pipe = "write_tickets"

[concept.Ticket]
description = "A ticket"

[concept.Ticket.structure]
code = {{ type = "text", description = "The ticket code", required = true, pattern = "^[a-z]{{8}}x$" }}

[pipe.write_tickets]
description = "Write the tickets"
output = "Ticket[{count}]"
"""


def _tickets_raw(*, codes: list[str]) -> dict[str, Any]:
    return {"stuff_code": "tickets", "concept": "typed_values_test.Ticket", "content": [{"code": code} for code in codes]}


@pytest.fixture
def restored_library() -> Generator[None, None, None]:
    """Tear down the library a validation leaves open."""
    yield
    library_id = get_current_library_id_or_none()
    if library_id is not None:
        get_library_manager().teardown(library_id=library_id)
        clear_current_library()


@pytest_asyncio.fixture
async def tickets_clock(mocker: MockerFixture, restored_library: None) -> SearchClock:
    """The method of the tickets loaded and current, and a clock on which the values of one memory have four searches."""
    del restored_library
    await validate_bundle(mthds_contents=[_TICKETS_MTHDS])
    clock = SearchClock.install(mocker=mocker)
    mocker.patch.object(contract_facts, "PATTERN_INPUT_SEARCH_BUDGET_SECONDS", _BUDGETED_SEARCHES * SEARCH_SECONDS)
    return clock


@pytest.mark.asyncio(loop_scope="function")
class TestTypedValuesPatternSearches:
    async def test_the_items_of_a_memory_typed_again_share_one_budget(self, tickets_clock: SearchClock) -> None:
        """A list whose searches fit the budget is typed; a longer one is refused once the budget is spent."""
        codes = codes_ending_in_x(count=20)
        fitting = codes[:_BUDGETED_SEARCHES]
        hydrated = hydrate_working_memory({"root": {"tickets": _tickets_raw(codes=fitting)}, "aliases": {}})
        assert hydrated.get_stuff(name="tickets").content.smart_dump() == {"items": [{"code": code} for code in fitting]}

        tickets_clock.searched_texts.clear()
        with pytest.raises(PipeJobError, match="tickets"):
            hydrate_working_memory({"root": {"tickets": _tickets_raw(codes=codes)}, "aliases": {}})
        assert tickets_clock.searched_texts == codes[:_BUDGETED_SEARCHES]

    async def test_the_values_of_one_memory_share_one_budget(self, tickets_clock: SearchClock) -> None:
        codes = codes_ending_in_x(count=6)
        root = {"first": _tickets_raw(codes=codes[:3]), "second": _tickets_raw(codes=codes[3:])}
        with pytest.raises(PipeJobError, match="second"):
            hydrate_working_memory({"root": root, "aliases": {}})
        assert tickets_clock.searched_texts == codes[:_BUDGETED_SEARCHES]

    async def test_a_text_repeated_in_a_memory_is_searched_once(self, tickets_clock: SearchClock) -> None:
        hydrated = hydrate_working_memory({"root": {"tickets": _tickets_raw(codes=["abx"] * 50)}, "aliases": {}})
        assert hydrated.get_stuff(name="tickets").content.smart_dump() == {"items": [{"code": "abx"}] * 50}
        assert tickets_clock.searched_texts == ["abx"]

    async def test_typing_inside_work_that_has_a_budget_spends_that_one(self, tickets_clock: SearchClock) -> None:
        """No budget is opened for the memory, so its own limit does not apply, and the time comes off the budget around it."""
        codes = codes_ending_in_x(count=_BUDGETED_SEARCHES + 2)
        outer = PatternSearchBudget(seconds=(len(codes) + 1) * SEARCH_SECONDS, holder="one run's inputs")
        with charging_pattern_searches_to(budget=outer):
            hydrate_working_memory({"root": {"tickets": _tickets_raw(codes=codes)}, "aliases": {}})
            assert outer.remaining == SEARCH_SECONDS
            with pytest.raises(PipeJobError):
                hydrate_working_memory({"root": {"tickets": _tickets_raw(codes=["other_1x", "other_2x"])}, "aliases": {}})
        assert tickets_clock.searched_texts == [*codes, "other_1x"]

    async def test_a_memory_a_leaf_receives_is_typed_within_one_budget(self, tickets_clock: SearchClock) -> None:
        """The memory of a prompt or of a print, typed again in another process, is one memory."""
        codes = codes_ending_in_x(count=20)
        ticket_concept = get_concept_library().get_required_concept(concept_ref="typed_values_test.Ticket")
        ticket_class = get_class_registry().get_required_subclass(name=ticket_concept.structure_class_name, base_class=StuffContent)
        tickets = ListContent[StuffContent](items=[ticket_class.model_construct(code=code) for code in codes])
        memory = WorkingMemoryFactory.make_from_single_stuff(StuffFactory.make_stuff(concept=ticket_concept, name="tickets", content=tickets))
        transport = LibraryMemoryTransport()
        packed = transport.pack(working_memory=memory)
        received = type(packed).model_validate(json.loads(packed.model_dump_json()))
        with pytest.raises(PipeJobError, match="tickets"):
            async with transport.unpacked(transported_memory=received):
                pass
        assert tickets_clock.searched_texts == codes[:_BUDGETED_SEARCHES]

    @pytest.mark.usefixtures("restored_library")
    async def test_the_results_a_parallel_combines_share_one_budget(self, mocker: MockerFixture) -> None:
        clock = SearchClock.install(mocker=mocker)
        mocker.patch.object(contract_facts, "PATTERN_INPUT_SEARCH_BUDGET_SECONDS", _BUDGETED_SEARCHES * SEARCH_SECONDS)
        fitting = codes_ending_in_x(count=_BUDGETED_SEARCHES)
        response = await PipelexMTHDSProtocol(pipe_run_mode=PipeRunMode.LIVE).execute(mthds_contents=[_parallel_mthds(codes=fitting)])
        assert response.pipe_output is not None
        clock.searched_texts.clear()

        codes = codes_ending_in_x(count=12)
        with pytest.raises(PipelexError):
            await PipelexMTHDSProtocol(pipe_run_mode=PipeRunMode.LIVE).execute(mthds_contents=[_parallel_mthds(codes=codes)])
        assert clock.searched_texts == codes[:_BUDGETED_SEARCHES]

    @pytest.mark.usefixtures("restored_library")
    async def test_the_mocks_of_one_validation_share_one_budget(self, mocker: MockerFixture) -> None:
        """The dry runs of a validation stop searching once their budget is spent, and the validation is refused naming it."""
        clock = SearchClock.install(mocker=mocker)
        budgeted_searches = 12
        budget_seconds = budgeted_searches * SEARCH_SECONDS
        mocker.patch.object(pattern_search_budgets, "get_max_method_load_pattern_search_seconds", return_value=budget_seconds)
        report = await validate_bundles_in_process(mthds_contents=[_mocked_tickets_mthds(count=2)], allow_signatures=True)
        assert report.pending_signatures
        assert 0 < len(clock.searched_texts) < budgeted_searches
        clock.searched_texts.clear()

        with pytest.raises(ValidateBundleError) as exc_info:
            await validate_bundles_in_process(mthds_contents=[_mocked_tickets_mthds(count=40)], allow_signatures=True)
        assert len(clock.searched_texts) == budgeted_searches
        problem = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert [(item.code, item.params.as_wire() if item.params is not None else None) for item in problem.errors or []] == [
            (PipelexErrorCode.DEPLOYMENT_VALIDATION_DEADLINE_EXCEEDED, {"limit": budget_seconds})
        ]
