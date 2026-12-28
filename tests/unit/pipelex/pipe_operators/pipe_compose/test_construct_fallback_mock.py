from collections.abc import Callable

import pytest

from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.pipe_machinery.pipe_factory import PipeFactory
from pipelex.pipe_operators.compose.pipe_compose import PipeCompose
from pipelex.pipe_operators.compose.pipe_compose_blueprint import PipeComposeBlueprint
from pipelex.system.job_metadata import JobMetadata, RunMetadata


def _compose_pipe(*, pipe_code: str) -> PipeCompose:
    return PipeFactory[PipeCompose].make_from_blueprint(
        domain_code="test_domain",
        pipe_code=pipe_code,
        blueprint=PipeComposeBlueprint.model_validate(
            {
                "description": "Compose an image",
                "inputs": {"caption": "native.Text"},
                "output": "native.Image",
                "construct": {"url": "https://example.com/picture.png", "caption": {"from": "caption.text"}},
            }
        ),
    )


async def _fallback_caption(*, pipe_code: str) -> str | None:
    output = await _compose_pipe(pipe_code=pipe_code)._make_mock_construct_output(  # ruff: ignore[private-member-access]  # pyright: ignore[reportPrivateUsage]
        job_metadata=JobMetadata(
            run_metadata=RunMetadata(storage_scope="test/scope", read_scope=None, user_id="u", pipeline_run_id="run_construct_fallback")
        ),
        working_memory=WorkingMemoryFactory.make_empty(),
        output_name="picture",
    )
    return output.main_stuff.content_as(ImageContent).caption


class TestConstructFallbackMock:
    @pytest.mark.asyncio
    async def test_the_mock_of_a_failed_construct_is_drawn_from_its_pipe(self, load_empty_library: Callable[[], None]) -> None:
        """The mock standing for a composed output is the same on every dry run, and another for another pipe."""
        load_empty_library()
        caption = await _fallback_caption(pipe_code="compose_picture")
        assert caption == await _fallback_caption(pipe_code="compose_picture")
        assert caption != await _fallback_caption(pipe_code="compose_other_picture")
