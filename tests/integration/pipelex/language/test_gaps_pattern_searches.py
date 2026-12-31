"""The pattern searches of a list with gaps: a gap is never searched and costs nothing, and the items around it are charged in full."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
import pytest_asyncio

from pipelex.base_exceptions import PipelexError
from pipelex.core.memory.input_shaper import InputShaper
from pipelex.core.pipes import pattern_search_budgets
from pipelex.core.pipes.inputs.input_stuff_specs_factory import InputStuffSpecsFactory
from pipelex.core.pipes.pattern_search_budgets import run_input_pattern_searches
from pipelex.interpreter_hub import clear_current_library, get_concept_library, get_current_library_id_or_none, get_library_manager
from pipelex.language import contract_facts
from pipelex.pipeline.validate_bundle import validate_bundle
from pipelex.runtime_bridge.primitives.hydration import hydrate_working_memory
from tests.helpers.pattern_search_clock import SEARCH_SECONDS, SearchClock, codes_ending_in_x

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Callable

    from pytest_mock import MockerFixture

    from pipelex.core.memory.working_memory import WorkingMemory

_BUDGETED_SEARCHES = 4
_DOMAIN = "gaps_and_patterns_test"
_MTHDS = f"""
domain = "{_DOMAIN}"
description = "Tickets whose codes follow a pattern, some of which are missing"
main_pipe = "list_tickets"

[concept.Ticket]
description = "A ticket"

[concept.Ticket.structure]
code = {{ type = "text", description = "The ticket code", required = true, pattern = "^.*x$" }}

[pipe.list_tickets]
type = "PipeCompose"
description = "List the tickets"
inputs = {{ tickets = "Ticket[]" }}
output = "Text"
template = "$tickets"
"""
# The reason breaks the pattern of the codes, so a gap searched as an item would be refused, and charged.
_GAP = {"_absent": True, "variable_name": "tickets", "kind": "not_provided", "reason": "The ticket was lost."}


def _items_around_gaps(*, codes: list[str]) -> list[dict[str, Any]]:
    """The tickets, each after a gap, and a last gap."""
    return [item for code in codes for item in (_GAP, {"code": code})] + [_GAP]


def _shape(items: Any) -> WorkingMemory:  # kw-only: ignore
    input_specs = InputStuffSpecsFactory.make_from_blueprint(
        concept_provider=get_concept_library(), domain_code=_DOMAIN, blueprint={"tickets": "Ticket?[]"}
    )
    with run_input_pattern_searches():
        return InputShaper.shape({"tickets": items}, concept_provider=get_concept_library(), input_specs=input_specs, read_scope=None)


def _hydrate(items: list[dict[str, Any]]) -> WorkingMemory:  # kw-only: ignore
    root = {"tickets": {"stuff_code": "tickets", "concept": f"{_DOMAIN}.Ticket", "content": items}}
    return hydrate_working_memory({"root": root, "aliases": {}})


@pytest_asyncio.fixture
async def search_clock(mocker: MockerFixture) -> AsyncGenerator[SearchClock, None]:
    """The tickets' method loaded, and a clock on which one run's inputs, and one memory, have four searches each."""
    await validate_bundle(mthds_contents=[_MTHDS])
    clock = SearchClock.install(mocker=mocker)
    budget_seconds = _BUDGETED_SEARCHES * SEARCH_SECONDS
    mocker.patch.object(contract_facts, "PATTERN_INPUT_SEARCH_BUDGET_SECONDS", budget_seconds)
    mocker.patch.object(pattern_search_budgets, "get_max_run_input_pattern_search_seconds", return_value=budget_seconds)
    yield clock
    library_id = get_current_library_id_or_none()
    if library_id is not None:
        get_library_manager().teardown(library_id=library_id)
        clear_current_library()


@pytest.mark.asyncio(loop_scope="function")
class TestGapsPatternSearches:
    @pytest.mark.parametrize("type_items", [_shape, _hydrate], ids=["a run's input", "a run's memory"])
    async def test_a_gap_costs_the_budget_nothing_and_the_items_around_it_are_charged(
        self, search_clock: SearchClock, type_items: Callable[[list[dict[str, Any]]], WorkingMemory]
    ) -> None:
        codes = codes_ending_in_x(count=_BUDGETED_SEARCHES + 1)
        fitting_items = _items_around_gaps(codes=codes[:_BUDGETED_SEARCHES])

        typed = type_items(fitting_items).get_stuff("tickets").content.smart_dump()

        assert isinstance(typed, dict)
        assert [item.get("code", item.get("reason")) for item in typed["items"]] == [item.get("code", item.get("reason")) for item in fitting_items]
        assert search_clock.searched_texts == codes[:_BUDGETED_SEARCHES]

        search_clock.searched_texts.clear()
        with pytest.raises(PipelexError, match="tickets"):
            type_items(_items_around_gaps(codes=codes))
        assert search_clock.searched_texts == codes[:_BUDGETED_SEARCHES]
