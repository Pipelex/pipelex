"""Each signature's `file_formats` is judged against its slot's concept as written, whatever list the reconciliation keeps:
an implementation narrowing the signature's list does not hide a token the signature promises and the concept rules out.
"""

from itertools import permutations

import pytest

from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.system.pipe_run_mode import PipeRunMode

PNG_DATA_URL = "data:image/png;base64,iVBORw0KGgo="

_SIGNATURE = """
domain      = "signature_lists_judged"
description = "Look at pictures"

[pipe.look]
description = "Look at a picture"
inputs      = {{ picture = {{ concept = "Image", file_formats = [{formats}] }} }}
output      = "Text"
"""

_IMPLEMENTATION = """
domain      = "signature_lists_judged"
description = "Look at pictures"
main_pipe   = "look"

[pipe.look]
type        = "PipeCompose"
description = "Look at a picture"
inputs      = { picture = { concept = "Image", file_formats = ["png"] } }
output      = "Text"
template    = "{{ picture.url }}"
"""


async def _run(*, mthds_contents: list[str]) -> None:
    await PipelexMTHDSProtocol(pipe_run_mode=PipeRunMode.DRY).execute(
        mthds_contents=mthds_contents, inputs={"picture": {"concept": "Image", "content": {"url": PNG_DATA_URL}}}
    )


@pytest.mark.asyncio(loop_scope="class")
class TestSignatureFileFormatsJudged:
    async def test_a_signature_listing_a_format_its_concept_rules_out_is_refused_beside_a_narrower_implementation(self):
        for order in permutations([_SIGNATURE.format(formats='"png", "pdf"'), _IMPLEMENTATION]):
            with pytest.raises(ValidateBundleError) as raised:
                await _run(mthds_contents=list(order))
            message = str(raised.value)
            assert "signature of pipe 'look'" in message
            assert "'pdf'" in message

    async def test_a_signature_listing_only_formats_its_concept_takes_passes(self):
        await _run(mthds_contents=[_SIGNATURE.format(formats='"png", "jpeg"'), _IMPLEMENTATION])
