"""The run's setup judges a file against a step slot only when that step is certain to run with it: in a batch, only when
every list the batch iterates over holds an item along the file's own path, and a step reached both inside and outside a
batch is judged as the one outside it, which runs whatever the lists hold.
"""

import base64
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from pipelex.pipeline.exceptions import PipelineInputFileFormatError
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.system.pipe_run_mode import PipeRunMode

if TYPE_CHECKING:
    from mthds.protocol.pipeline_inputs import PipelineInputs

PDF_BYTES = Path("tests/data/documents/solar_system.pdf").read_bytes()
PNG_BYTES = Path("tests/data/images/logo-tiny.png").read_bytes()

_NESTED_BATCH_BUNDLE = """
domain      = "reach_nested_batch"
description = "Sign each case's contract once for each of its notes"
main_pipe   = "main"

[concept.Case]
description = "A case file"

[concept.Case.structure]
contract = { type = "concept", concept_ref = "native.Document", description = "Its contract", required = true }
notes    = { type = "list", item_type = "text", description = "Its notes", required = true }

[pipe.main]
type        = "PipeSequence"
description = "Sign every case"
inputs      = { cases = "Case[]" }
output      = "Text[]"
steps       = [{ pipe = "per_case", batch_over = "cases", batch_as = "case", result = "signed_cases" }]

[pipe.per_case]
type        = "PipeSequence"
description = "Sign one case's contract for each of its notes"
inputs      = { case = "Case" }
output      = "Text[]"
steps       = [
    { from = "case.contract", result = "contract" },
    { pipe = "sign", batch_over = "case.notes", batch_as = "note", result = "signed" },
]

[pipe.sign]
type        = "PipeCompose"
description = "Sign the contract for one note"
inputs      = { contract = { concept = "Document", file_formats = ["pdf"] }, note = "Text" }
output      = "Text"
template    = "{{ note.text }}: {{ contract.url }}"
"""

_BATCHED_THEN_DIRECT_BUNDLE = """
domain      = "reach_batched_then_direct"
description = "Read the form once per name, then once more"
main_pipe   = "main"

[pipe.main]
type        = "PipeSequence"
description = "Read the form for each name, then read it again"
inputs      = { form = "Document", names = "Text[]" }
output      = "Text"
steps       = [
    { pipe = "per_name", batch_over = "names", batch_as = "name", result = "per_name_texts" },
    { pipe = "read_form", result = "final" },
]

[pipe.per_name]
type        = "PipeSequence"
description = "Read the form for one name"
inputs      = { form = "Document", name = "Text" }
output      = "Text"
steps       = [{ pipe = "read_form", result = "read" }, { pipe = "greet", result = "greeting" }]

[pipe.greet]
type        = "PipeCompose"
description = "Greet the name on the form"
inputs      = { name = "Text", read = "Text" }
output      = "Text"
template    = "{{ name.text }}: {{ read.text }}"

[pipe.read_form]
type        = "PipeCompose"
description = "Read the form"
inputs      = { form = { concept = "Document", file_formats = ["pdf"] } }
output      = "Text"
template    = "{{ form.url }}"
"""


def _data_url(*, raw_bytes: bytes) -> str:
    return f"data:application/octet-stream;base64,{base64.b64encode(raw_bytes).decode('ascii')}"


def _case(*, contract_bytes: bytes, notes: list[str]) -> dict[str, Any]:
    return {"contract": {"url": _data_url(raw_bytes=contract_bytes)}, "notes": notes}


@pytest.mark.asyncio(loop_scope="class")
class TestFileFormatsReachAtSetup:
    async def test_a_case_whose_own_list_is_empty_is_not_judged_against_the_inner_step(self):
        """The second case has no notes, so its contract reaches no `sign`, whatever the first case holds."""
        runner = PipelexMTHDSProtocol(pipe_run_mode=PipeRunMode.LIVE)
        cases = [_case(contract_bytes=PDF_BYTES, notes=["urgent"]), _case(contract_bytes=PNG_BYTES, notes=[])]
        inputs: PipelineInputs = {"cases": {"concept": "Case", "content": cases}}
        await runner.execute(mthds_contents=[_NESTED_BATCH_BUNDLE], inputs=inputs)

    async def test_a_case_whose_own_list_holds_an_item_is_judged_against_the_inner_step(self):
        runner = PipelexMTHDSProtocol(pipe_run_mode=PipeRunMode.LIVE)
        cases = [_case(contract_bytes=PDF_BYTES, notes=[]), _case(contract_bytes=PNG_BYTES, notes=["urgent"])]
        inputs: PipelineInputs = {"cases": {"concept": "Case", "content": cases}}
        with pytest.raises(PipelineInputFileFormatError) as raised:
            await runner.execute(mthds_contents=[_NESTED_BATCH_BUNDLE], inputs=inputs)
        assert raised.value.problem_params() == {"input": "cases", "field": "contract.mime_type"}
        assert "sign" in str(raised.value)

    async def test_a_step_reached_in_a_batch_and_directly_is_judged_over_an_empty_list(self):
        """`read_form` runs at the end whatever `names` holds, so its slot judges the form before the run."""
        runner = PipelexMTHDSProtocol(pipe_run_mode=PipeRunMode.LIVE)
        inputs: PipelineInputs = {
            "form": {"concept": "Document", "content": {"url": _data_url(raw_bytes=PNG_BYTES)}},
            "names": {"concept": "Text", "content": []},
        }
        with pytest.raises(PipelineInputFileFormatError) as raised:
            await runner.execute(mthds_contents=[_BATCHED_THEN_DIRECT_BUNDLE], inputs=inputs)
        assert raised.value.problem_params() == {"input": "form", "field": "mime_type"}
        assert "read_form" in str(raised.value)
