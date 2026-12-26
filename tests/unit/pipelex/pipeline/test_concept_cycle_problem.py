"""A bundle refused for a cycle of concepts names the cycle and its kind in the problem its caller reads.

The published advice of `method.cycle` is to follow `params.cycle`, so the item carries the declarations around the
cycle, in the direction the author wrote them, the first one repeated at the end.
"""

from typing import ClassVar

import pytest
from mthds.protocol.problem.registry import CoreCode, MethodCycleKind

from pipelex.errors.problem import ProblemView
from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.validate_bundle import validate_bundle


class ConceptCycleProblemCases:
    # Three concepts rather than two: a cycle of two reads the same in both directions.
    REFINES: ClassVar[str] = """
domain = "zoo"
description = "Concepts refining each other"

[concept.Animal]
description = "An animal"
refines = "Mammal"

[concept.Mammal]
description = "A mammal"
refines = "Cat"

[concept.Cat]
description = "A cat"
refines = "Animal"
"""

    REFINES_ITSELF: ClassVar[str] = """
domain = "zoo"
description = "A concept refining itself"

[concept.Animal]
description = "An animal"
refines = "Animal"
"""

    # The concepts share one code across domains, so that only their full refs tell them apart.
    REFINES_FROM_ZOO: ClassVar[str] = """
domain = "zoo"
description = "The zoo's side of the cycle"

[concept.Animal]
description = "An animal of the zoo"
refines = "farm.Animal"
"""

    REFINES_FROM_FARM: ClassVar[str] = """
domain = "farm"
description = "The farm's side of the cycle"

[concept.Animal]
description = "An animal of the farm"
refines = "zoo.Animal"
"""

    STRUCTURE: ClassVar[str] = """
domain = "zoo"
description = "Concepts holding each other"

[concept.Keeper]
description = "A keeper"

[concept.Keeper.structure]
cage = { type = "concept", concept_ref = "zoo.Cage", description = "The cage the keeper looks after" }

[concept.Cage]
description = "A cage"

[concept.Cage.structure]
lion = { type = "concept", concept_ref = "zoo.Lion", description = "The lion in the cage" }

[concept.Lion]
description = "A lion"

[concept.Lion.structure]
keeper = { type = "concept", concept_ref = "zoo.Keeper", description = "The keeper of the lion" }
"""

    CASES: ClassVar[list[tuple[str, list[str], MethodCycleKind, list[str]]]] = [
        ("refines", [REFINES], MethodCycleKind.REFINES, ["zoo.Animal", "zoo.Mammal", "zoo.Cat"]),
        ("refines_itself", [REFINES_ITSELF], MethodCycleKind.REFINES, ["zoo.Animal"]),
        ("refines_across_domains", [REFINES_FROM_ZOO, REFINES_FROM_FARM], MethodCycleKind.REFINES, ["zoo.Animal", "farm.Animal"]),
        ("structure", [STRUCTURE], MethodCycleKind.STRUCTURE, ["zoo.Keeper", "zoo.Cage", "zoo.Lion"]),
    ]


def _closed_cycles(*, around: list[str]) -> list[list[str]]:
    """Every way to write one cycle: from each of its concepts, back to it, always in the same direction."""
    return [[*around[start:], *around[: start + 1]] for start in range(len(around))]


class TestConceptCycleProblem:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("topic", "mthds_contents", "kind", "around"),
        ConceptCycleProblemCases.CASES,
        ids=[topic for topic, *_ in ConceptCycleProblemCases.CASES],
    )
    async def test_the_item_names_the_cycle(self, topic: str, mthds_contents: list[str], kind: MethodCycleKind, around: list[str]) -> None:
        with pytest.raises(ValidateBundleError) as raised:
            await validate_bundle(mthds_contents=mthds_contents)

        problem = raised.value.to_problem(view=ProblemView.CALLER)
        assert problem.errors is not None
        [item] = problem.errors
        assert item.code == CoreCode.METHOD_CYCLE
        assert item.params is not None
        params = item.params.as_wire()
        assert params["kind"] == kind, topic
        # Where the cycle starts carries no meaning, but its direction does.
        assert params["cycle"] in _closed_cycles(around=around), topic
        assert item.detail == f"These declarations form a cycle: {', '.join(params['cycle'])}."
        # The runtime's own message, which the CLIs print, spells the same cycle.
        assert " -> ".join(params["cycle"]) in raised.value.message
