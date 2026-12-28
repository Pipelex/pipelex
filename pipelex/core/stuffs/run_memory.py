"""What a run keeps in memory of what its steps give, and the question asked before it goes on with it.

A step's output stays in the run's working memory until the run ends, so a run of many steps holds the sum of what they gave,
whatever each of them was allowed. The run's tally (`pipelex.tools.uri.url_text_budget`) adds it to the stored texts and values
the run read, and the work policy is asked about the totals (`WorkPlace.RUN_MEMORY`).
"""

from pipelex.core.stuffs.held_values import measure_held_amounts
from pipelex.system.work_policy import is_work_policy_askable
from pipelex.tools.uri.url_text_budget import RunUrlTextTally, get_scoped_run_url_text_tally


def ask_to_hold_result(*, result: object) -> None:
    """Ask the work policy whether the run may keep `result` beside all it holds. Nothing is measured when nobody will answer.

    A pipe operator asks for its output. A host that runs a part of the run as a workflow of its own, such as a batch's branch,
    asks in the workflow that receives the part's result, whose steps were counted on the part's own tally.

    Raises:
        WorkRefusedError: The policy refuses what the run would hold in all.
    """
    if not is_work_policy_askable():
        return
    held = measure_held_amounts(value=result)
    # Outside any run's scope, such as for an operator called on its own, the result is judged alone.
    tally = get_scoped_run_url_text_tally() or RunUrlTextTally()
    tally.ask_to_hold(values=held.values, characters=held.characters)
