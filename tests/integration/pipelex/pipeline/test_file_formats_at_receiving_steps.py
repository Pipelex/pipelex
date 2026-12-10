"""A file the run's setup reads is judged against every step slot certain to receive it, not only the entry slot: a later
step narrowing the formats refuses the file before the run, as `input.invalid` naming the file's path from its input.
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

_BUNDLE = """
domain      = "receiving_steps"
description = "An entry taking any document, whose steps take only PDFs"
main_pipe   = "main"

[pipe.main]
type        = "PipeSequence"
description = "Read the contract, then each annex"
inputs      = { contract = "Document", annexes = "Document[]" }
output      = "Text[]"
steps       = [
    { pipe = "read_contract", result = "contract_text" },
    { pipe = "read_annex", batch_over = "annexes", batch_as = "annex", result = "annex_texts" },
]

[pipe.read_contract]
type        = "PipeCompose"
description = "Read the contract"
inputs      = { contract = { concept = "Document", file_formats = ["pdf"] } }
output      = "Text"
template    = "{{ contract.url }}"

[pipe.read_annex]
type        = "PipeCompose"
description = "Read an annex"
inputs      = { annex = { concept = "Document", file_formats = ["pdf"] } }
output      = "Text"
template    = "{{ annex.url }}"
"""


def _data_url(*, mime_type: str, raw_bytes: bytes) -> str:
    return f"data:{mime_type};base64,{base64.b64encode(raw_bytes).decode('ascii')}"


def _document(*, raw_bytes: bytes) -> dict[str, Any]:
    return {"concept": "Document", "content": {"url": _data_url(mime_type="application/octet-stream", raw_bytes=raw_bytes)}}


@pytest.mark.asyncio(loop_scope="class")
class TestFileFormatsAtReceivingSteps:
    async def test_files_every_receiving_slot_takes_run(self):
        runner = PipelexMTHDSProtocol(pipe_run_mode=PipeRunMode.LIVE)
        inputs: PipelineInputs = {
            "contract": _document(raw_bytes=PDF_BYTES),
            "annexes": {"concept": "Document", "content": [{"url": _data_url(mime_type="application/pdf", raw_bytes=PDF_BYTES)}]},
        }
        response = await runner.execute(mthds_contents=[_BUNDLE], inputs=inputs)
        assert response.pipe_output.main_stuff.concept.code == "Text"

    @pytest.mark.parametrize(
        ("contract_bytes", "annex_bytes", "expected_input", "expected_step"),
        [
            pytest.param(PNG_BYTES, PDF_BYTES, "contract", "read_contract", id="a-step-slot"),
            pytest.param(PDF_BYTES, PNG_BYTES, "annexes", "read_annex", id="a-batch-item-slot"),
        ],
    )
    async def test_a_file_a_receiving_slot_refuses_fails_before_the_run(
        self, contract_bytes: bytes, annex_bytes: bytes, expected_input: str, expected_step: str
    ):
        runner = PipelexMTHDSProtocol(pipe_run_mode=PipeRunMode.LIVE)
        inputs: PipelineInputs = {
            "contract": _document(raw_bytes=contract_bytes),
            "annexes": {"concept": "Document", "content": [{"url": _data_url(mime_type="application/octet-stream", raw_bytes=annex_bytes)}]},
        }
        with pytest.raises(PipelineInputFileFormatError) as raised:
            await runner.execute(mthds_contents=[_BUNDLE], inputs=inputs)
        assert raised.value.own_error_code == "input.invalid"
        assert raised.value.problem_params() == {"input": expected_input, "field": "mime_type"}
        assert expected_step in str(raised.value)
