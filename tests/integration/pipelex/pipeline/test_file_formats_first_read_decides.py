"""A file the caller gave is judged on the type its first read decided, at the run's setup, for the whole run: the step
that receives it reuses that type rather than read the file again, so relocating the file to storage, which keeps only its
bytes, never reverses the setup's verdict (spec: mthds-format.md, "File Formats", the first read).
"""

import base64
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from pipelex.config import get_config
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.system.pipe_run_mode import PipeRunMode

if TYPE_CHECKING:
    from mthds.protocol.pipeline_inputs import PipelineInputs

PDF_BYTES = Path("tests/data/documents/solar_system.pdf").read_bytes()
PNG_BYTES = Path("tests/data/images/logo-tiny.png").read_bytes()
CSV_BYTES = Path("tests/data/documents/Team-Scores.csv").read_bytes()

_READ_THEN_SIGN_BUNDLE = """
domain      = "first_read_decides"
description = "Sign a contract"
main_pipe   = "main"

[pipe.main]
type        = "PipeSequence"
description = "Sign the contract"
inputs      = {{ contract = "Document" }}
output      = "Text"
steps       = [{{ pipe = "sign", result = "signed" }}]

[pipe.sign]
type        = "PipeCompose"
description = "Sign the contract"
inputs      = {{ contract = {{ concept = "Document", file_formats = ["{file_format}"] }} }}
output      = "Text"
template    = "Signed: {{{{ contract.url }}}}"
"""


def _data_url(*, media_type: str, raw_bytes: bytes) -> str:
    return f"data:{media_type};base64,{base64.b64encode(raw_bytes).decode('ascii')}"


def _runner(*, is_relocation_enabled: bool) -> PipelexMTHDSProtocol:
    execution_config = get_config().interpreter.pipeline_execution.model_copy(update={"is_normalize_data_urls_to_storage": is_relocation_enabled})
    return PipelexMTHDSProtocol(pipe_run_mode=PipeRunMode.LIVE, execution_config=execution_config)


@pytest.mark.asyncio(loop_scope="class")
class TestFileFormatsFirstReadDecides:
    @pytest.mark.parametrize("is_relocation_enabled", [True, False], ids=["relocated", "kept-inline"])
    async def test_a_data_url_header_decides_at_the_step_as_it_did_at_setup(self, is_relocation_enabled: bool):
        """The header names a PDF and outranks the bytes, so the setup accepts the file, and the step agrees."""
        inputs: PipelineInputs = {
            "contract": {"concept": "Document", "content": {"url": _data_url(media_type="application/pdf", raw_bytes=PNG_BYTES)}}
        }
        await _runner(is_relocation_enabled=is_relocation_enabled).execute(
            mthds_contents=[_READ_THEN_SIGN_BUNDLE.format(file_format="pdf")], inputs=inputs
        )

    @pytest.mark.parametrize("is_relocation_enabled", [True, False], ids=["relocated", "kept-inline"])
    async def test_a_nameless_csv_behind_a_generic_header_keeps_the_caller_s_declaration(self, is_relocation_enabled: bool):
        """A header saying only bytes declares nothing, and CSV bytes identify nothing, so the caller's `text/csv` decides."""
        content = {"url": _data_url(media_type="application/octet-stream", raw_bytes=CSV_BYTES), "mime_type": "text/csv"}
        inputs: PipelineInputs = {"contract": {"concept": "Document", "content": content}}
        await _runner(is_relocation_enabled=is_relocation_enabled).execute(
            mthds_contents=[_READ_THEN_SIGN_BUNDLE.format(file_format="csv")], inputs=inputs
        )
