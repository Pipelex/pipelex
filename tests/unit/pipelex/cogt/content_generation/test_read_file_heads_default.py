from typing import cast

import pytest
from mthds.protocol.problem.registry import CoreCode

from pipelex.cogt.content_generation.cogt_run_params import CogtRunParams
from pipelex.cogt.content_generation.content_generator_protocol import ContentGeneratorProtocol
from pipelex.cogt.content_generation.exceptions import FileHeadReaderMisconfiguredError
from pipelex.errors.problem import ProblemView
from pipelex.system.job_metadata import JobMetadata, RunMetadata
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.tools.uri.uri_read_scope import UriReference


class _ContentGeneratorPredatingTheHeadRead:
    """A content generator that implements no `read_file_heads`, as a host runtime's that predates it, and so inherits the default."""


@pytest.mark.asyncio(loop_scope="class")
class TestReadFileHeadsDefault:
    async def test_a_content_generator_without_the_leaf_refuses_as_misconfigured(self) -> None:
        """The default body refuses loudly, rather than handing back `None` for the step to await."""
        generator = cast("ContentGeneratorProtocol", _ContentGeneratorPredatingTheHeadRead())

        with pytest.raises(FileHeadReaderMisconfiguredError) as exc_info:
            await ContentGeneratorProtocol.read_file_heads(
                generator,
                job_metadata=JobMetadata(run_metadata=RunMetadata(storage_scope="org/run", read_scope=None, user_id="u", pipeline_run_id="run")),
                cogt_run_params=CogtRunParams(run_mode=PipeRunMode.LIVE),
                uri_references=[UriReference(uri="pipelex-storage://org/run/assets/report.pdf", position="the produced file 'mime_type'")],
            )

        wire = exc_info.value.to_problem(view=ProblemView.CALLER).to_wire()
        assert wire.get("code") == CoreCode.RUNTIME_MISCONFIGURED
        assert "_ContentGeneratorPredatingTheHeadRead" in str(exc_info.value)
