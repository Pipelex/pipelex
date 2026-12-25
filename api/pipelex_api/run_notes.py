"""The notes a completed run carries on the parts of its result it could not build, in the view of whoever reads them.

A run that completed answers a 200 even when a best-effort part of its result failed, its execution graph, its token usage
or the description of its data: the part is null, and a note beside it, a `pipe_output` field whose name ends in `_error`,
says why. The runtime writes a note from the exception that stopped it, so the note is worded for the operator. This module
gives it the view every problem document takes (`pipelex_api.problem_view`): the operator reads it as written, and a caller
reads a sentence saying which part is missing and why in general terms, while the note itself goes to the server's log.

The rule holds by the field's name, so a note the runtime adds later takes the caller's view with no change here, under a
general sentence until `CALLER_SENTENCES` holds one of its own.
"""

from collections.abc import Mapping
from typing import Any

from pipelex import log
from pipelex.errors.problem import ProblemView

RUN_NOTE_FIELD_SUFFIX = "_error"

_REPORT_STEP = "Report it to whoever runs this server, with the request's id: the server's log says more."

CALLER_SENTENCES: Mapping[str, str] = {
    "graph_assembly_error": (
        f"The run completed, but its execution graph is missing: the run's trace events could not be read or assembled. {_REPORT_STEP}"
    ),
    "usage_assembly_error": (f"The run completed, but its token usage is missing: the run's trace events could not be read. {_REPORT_STEP}"),
    "pipe_io_artifacts_error": (
        f"The run completed, but the description of its inputs and outputs is missing: it could not be built from the method. {_REPORT_STEP}"
    ),
}
"""What a caller reads in place of each note, by its `pipe_output` field."""

GENERAL_CALLER_SENTENCE = f"The run completed, but a part of its result is missing: it could not be built. {_REPORT_STEP}"
"""What a caller reads in place of a note that has no sentence of its own."""

WITHHELD_NOTES_MESSAGE = "A completed run's result is missing a part"


def apply_run_notes_view(*, pipe_output_dump: dict[str, Any], view: ProblemView, pipeline_run_id: str) -> None:
    """Rewrite, in place, the notes of a dumped `pipe_output` for a reader of `view`.

    The operator view keeps each note as the runtime wrote it. In the caller view each note becomes its caller sentence,
    and one warning carries every note as it was written, each under `pipe_output.<field>`. That record is written here
    because the process that raised the failure may be a worker, whose log is not this server's.

    Args:
        pipe_output_dump: The `pipe_output` object of the response, as JSON-ready values.
        view: The view of whoever receives the response.
        pipeline_run_id: The run's id, which the warning names.
    """
    match view:
        case ProblemView.OPERATOR:
            return
        case ProblemView.CALLER:
            pass
    notes = {name: note for name, note in pipe_output_dump.items() if name.endswith(RUN_NOTE_FIELD_SUFFIX) and note is not None}
    if not notes:
        return
    log.warning(
        WITHHELD_NOTES_MESSAGE,
        fields={"pipeline_run_id": pipeline_run_id} | {f"pipe_output.{name}": note for name, note in notes.items()},
    )
    for name in notes:
        pipe_output_dump[name] = CALLER_SENTENCES.get(name, GENERAL_CALLER_SENTENCE)
