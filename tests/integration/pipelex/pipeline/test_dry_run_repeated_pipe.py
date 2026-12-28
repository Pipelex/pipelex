"""A dry run gives each run of one pipe mocks of its own, the same whether or not the run is traced."""

from typing import Any

import pytest
from pydantic import BaseModel
from pytest_mock import MockerFixture

from pipelex.cogt.content_generation import dry_mock
from pipelex.pipeline.validate_bundle import validate_bundle

_QUOTE = """
domain = "quotes"
description = "Quotes compared"
main_pipe = "compare_quotes"

[concept.Quote]
description = "A quote"

[concept.Quote.structure]
price = { type = "number", description = "The price", required = true__BOUNDS__ }

[pipe.quote_price]
type = "PipeLLM"
description = "Quote a price"
inputs = { request = "Text" }
output = "Quote"
prompt = "Quote $request"
"""

_TWO_STEPS = """
[pipe.compare_quotes]
type = "PipeSequence"
description = "Compare two quotes"
inputs = { request = "Text" }
output = "Text"
steps = [
  { pipe = "quote_price", result = "first" },
  { pipe = "quote_price", result = "second" },
  { pipe = "write_comparison", result = "comparison" },
]

[pipe.write_comparison]
type = "PipeCompose"
description = "Compare them"
inputs = { first = "Quote", second = "Quote" }
output = "Text"
template = "{{ 100 / (first.price - second.price) }}"
"""

_BATCH = """
[pipe.compare_quotes]
type = "PipeSequence"
description = "Compare a quote per request"
inputs = { requests = "Text[3]" }
output = "Text"
steps = [
  { pipe = "quote_price", batch_over = "requests", batch_as = "request", result = "quotes" },
  { pipe = "write_comparison", result = "comparison" },
]

[pipe.write_comparison]
type = "PipeCompose"
description = "Compare them"
inputs = { quotes = "Quote[]" }
output = "Text"
template = "{{ 100 / (quotes[0].price - quotes[1].price) }} {{ 100 / (quotes[1].price - quotes[2].price) }}"
"""

_NARROW_BOUNDS = ", minimum = 1, maximum = 5"
_SCORE_BOUNDS = ", minimum = 0, maximum = 1"


def _bundle(*, steps: str, bounds: str) -> str:
    return _QUOTE.replace("__BOUNDS__", bounds) + steps


@pytest.mark.asyncio(loop_scope="class")
class TestDryRunRepeatedPipe:
    @pytest.mark.parametrize("bounds", ["", _NARROW_BOUNDS, _SCORE_BOUNDS], ids=["unbounded", "one-to-five", "score"])
    @pytest.mark.parametrize("steps", [_TWO_STEPS, _BATCH], ids=["two-steps", "batch"])
    async def test_a_method_dividing_by_the_difference_of_two_runs_is_accepted(self, steps: str, bounds: str, mocker: MockerFixture) -> None:
        built: list[Any] = []
        build = dry_mock.build_mock_object

        def record_build(model_class: type[BaseModel], **field_values: Any) -> BaseModel:
            mock = build(model_class, **field_values)
            built.append(mock.model_dump())
            return mock

        mocker.patch.object(dry_mock, "build_mock_object", record_build)
        builds: list[list[Any]] = []
        for traces_graph in (False, True):
            result = await validate_bundle(mthds_contents=[_bundle(steps=steps, bounds=bounds)], traces_graph=traces_graph)
            assert (result.graph_spec is not None) is traces_graph
            builds.append(sorted(built, key=repr))
            built.clear()
        untraced, traced = builds
        assert len({mock["price"] for mock in untraced}) == len(untraced) > 1
        assert traced == untraced
