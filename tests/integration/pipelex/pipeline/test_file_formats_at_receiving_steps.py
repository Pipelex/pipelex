"""A file the run's setup reads is judged against every step slot certain to receive it, not only the entry slot: a later
step narrowing the formats refuses the file before the run, as `input.invalid` naming the file's path from its input.
"""

import base64
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from mthds.protocol.problem.registry import CoreCode
from pytest_mock import MockerFixture

from pipelex.errors.problem import ProblemView
from pipelex.pipeline.exceptions import PipelineExecutionError, PipelineInputFileFormatError
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.system.pipe_run_mode import PipeRunMode
from tests.unit.pipelex.tools.misc.served_response import served_response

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


_CONDITION_BUNDLE = """
domain      = "receiving_steps_condition"
description = "An entry taking any document, routing it to a lane whose step takes only PDFs"
main_pipe   = "route"

[pipe.route]
type            = "PipeCondition"
description     = "Choose the lane the request names"
inputs          = { contract = "Document", lane = "Text" }
output          = "Text"
expression      = "lane.text"
outcomes        = { strict = "read_pdf", loose = "read_any" }
default_outcome = "read_any"

[pipe.read_pdf]
type        = "PipeCompose"
description = "Read a PDF contract"
inputs      = { contract = { concept = "Document", file_formats = ["pdf"] } }
output      = "Text"
template    = "{{ contract.url }}"

[pipe.read_any]
type        = "PipeCompose"
description = "Read any contract"
inputs      = { contract = "Document" }
output      = "Text"
template    = "{{ contract.url }}"
"""

_EMPTY_BATCH_BUNDLE = """
domain      = "receiving_steps_batch"
description = "Fill a PDF form once for each name, the form shared by every branch"
main_pipe   = "main"

[pipe.main]
type        = "PipeSequence"
description = "Fill the form for each name"
inputs      = { form = "Document", names = "Text[]" }
output      = "Text[]"
steps       = [{ pipe = "fill_form", batch_over = "names", batch_as = "name", result = "filled" }]

[pipe.fill_form]
type        = "PipeCompose"
description = "Fill the form for one name"
inputs      = { form = { concept = "Document", file_formats = ["pdf"] }, name = "Text" }
output      = "Text"
template    = "{{ name.text }}: {{ form.url }}"
"""


@pytest.mark.asyncio(loop_scope="class")
class TestFileFormatsAtConditionalAndBatchedSteps:
    async def test_a_condition_selecting_a_narrower_step_refuses_the_file_when_that_step_runs(self):
        """The step is reached through a condition, so the setup does not judge it: it judges its own slot when it runs."""
        runner = PipelexMTHDSProtocol(pipe_run_mode=PipeRunMode.LIVE)
        inputs: PipelineInputs = {"contract": _document(raw_bytes=PNG_BYTES), "lane": {"concept": "Text", "content": "strict"}}
        with pytest.raises(PipelineExecutionError) as raised:
            await runner.execute(mthds_contents=[_CONDITION_BUNDLE], inputs=inputs)
        problem = raised.value.to_problem(view=ProblemView.CALLER)
        assert problem.code == CoreCode.INPUT_INVALID
        assert problem.params is not None
        assert problem.params.model_dump(exclude_none=True) == {"input": "contract", "field": "mime_type"}
        assert "read_pdf" in str(raised.value)

    async def test_a_condition_selecting_a_step_that_takes_the_file_runs(self):
        runner = PipelexMTHDSProtocol(pipe_run_mode=PipeRunMode.LIVE)
        inputs: PipelineInputs = {"contract": _document(raw_bytes=PNG_BYTES), "lane": {"concept": "Text", "content": "loose"}}
        response = await runner.execute(mthds_contents=[_CONDITION_BUNDLE], inputs=inputs)
        assert response.pipe_output.main_stuff.concept.code == "Text"

    async def test_a_shared_file_no_branch_receives_is_not_judged_against_the_branch(self):
        """Over an empty list no branch runs, so the form every branch would share reaches none of them."""
        runner = PipelexMTHDSProtocol(pipe_run_mode=PipeRunMode.LIVE)
        inputs: PipelineInputs = {"form": _document(raw_bytes=PNG_BYTES), "names": {"concept": "Text", "content": []}}
        await runner.execute(mthds_contents=[_EMPTY_BATCH_BUNDLE], inputs=inputs)

    async def test_a_shared_file_a_branch_receives_is_judged_before_the_run(self):
        runner = PipelexMTHDSProtocol(pipe_run_mode=PipeRunMode.LIVE)
        inputs: PipelineInputs = {"form": _document(raw_bytes=PNG_BYTES), "names": {"concept": "Text", "content": ["Ada"]}}
        with pytest.raises(PipelineInputFileFormatError) as raised:
            await runner.execute(mthds_contents=[_EMPTY_BATCH_BUNDLE], inputs=inputs)
        assert raised.value.problem_params() == {"input": "form", "field": "mime_type"}


_TABLE_BUNDLE = """
domain      = "receiving_steps_table"
description = "Read the scores from a CSV table given by its address"
main_pipe   = "read_scores"

[concept.Score]
description = "One team's score"
[concept.Score.structure]
team = { type = "text", required = true, description = "The team" }

[pipe.read_scores]
type        = "PipeStructure"
description = "Read the scores table"
inputs      = { table = { concept = "Document", file_formats = ["csv"] } }
output      = "Score[]"
"""

XLSX_BYTES = Path("tests/data/documents/Office-Budget.xlsx").read_bytes()


@pytest.mark.asyncio(loop_scope="class")
class TestFileFormatsAtTheFetchingStep:
    async def test_a_csv_only_slot_refuses_a_workbook_its_address_serves(self, mocker: MockerFixture):
        """The setup does not fetch the address; the table reader does, and the response is judged before it is parsed."""
        transport = httpx.MockTransport(
            lambda _request: served_response(
                content=XLSX_BYTES, headers={"Content-Type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
            )
        )
        mocker.patch("pipelex.tools.misc.file_fetch_utils.SsrfGuardedTransport", return_value=transport)
        runner = PipelexMTHDSProtocol(pipe_run_mode=PipeRunMode.LIVE)
        inputs: PipelineInputs = {"table": {"concept": "Document", "content": {"url": "https://example.com/scores.csv", "mime_type": "text/csv"}}}
        with pytest.raises(PipelineExecutionError) as raised:
            await runner.execute(mthds_contents=[_TABLE_BUNDLE], inputs=inputs)
        problem = raised.value.to_problem(view=ProblemView.CALLER)
        assert problem.code == CoreCode.INPUT_INVALID
        assert problem.params is not None
        assert problem.params.model_dump(exclude_none=True) == {"input": "table", "field": "mime_type"}
