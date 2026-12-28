"""The texts one step renders from several templates and keeps together until it ends.

A construct renders one text per template field and a judgment one per question, and each text is held until the whole
output, or the whole request, is built. Each render has its own budget, and the step has none of its own: `StepTexts`
counts the texts and what they hold, so that the work policy is asked about the step's total, and hands the event loop
back between two renders, so that a step of many templates does not hold the loop from its first to its last.
"""

import asyncio

from pipelex.system.telemetry.workflow_execution import get_workflow_execution
from pipelex.system.work_policy import WorkMeasure, WorkPlace, check_work, is_work_policy_askable


class StepTexts:
    """Counts the texts a step renders, asking the work policy at `place` before each render and once its text is known."""

    def __init__(self, *, place: WorkPlace) -> None:
        self._place = place
        self._text_count = 0
        self._characters = 0

    async def start_text(self) -> None:
        """Say that one more text is about to be rendered.

        Raises:
            WorkRefusedError: The work policy refuses one more text beside those the step keeps.
        """
        # In workflow code an orchestrator replays, handing the loop back frees nobody and would reorder what it schedules.
        if self._text_count > 0 and get_workflow_execution() is None:
            await asyncio.sleep(0)
        self._text_count += 1
        self._ask()

    def keep_text(self, *, text: str) -> None:
        """Count the text just rendered, which the step keeps.

        Raises:
            WorkRefusedError: The work policy refuses what the step's texts hold, this one included.
        """
        self._characters += len(text)
        self._ask()

    def _ask(self) -> None:
        if is_work_policy_askable():
            check_work(place=self._place, amounts={WorkMeasure.ITEMS: self._text_count, WorkMeasure.CHARACTERS: self._characters})
