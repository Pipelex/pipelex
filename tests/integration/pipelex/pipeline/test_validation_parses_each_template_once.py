import jinja2
import pytest
from pytest_mock import MockerFixture

from pipelex.pipeline.validate_bundle import validate_bundle

_PROMPT_MARKER = "Write a short note about the topic named marker-of-the-prompt"

_LLM_MTHDS = f"""
domain = "template_parse_sharing"
description = "A method whose one step reads its input in a prompt"
main_pipe = "write_note"

[pipe.write_note]
type = "PipeLLM"
description = "Write a note"
inputs = {{ topic = "Text" }}
output = "Text"
prompt = "{_PROMPT_MARKER}: {{{{ topic.text }}}}"
"""


@pytest.mark.asyncio(loop_scope="class")
class TestValidationParsesEachTemplateOnce:
    async def test_the_checks_and_the_dry_run_share_one_parse(self, mocker: MockerFixture) -> None:
        """The load's checks and the dry run read one tree; only the render's compile parses the prompt again."""
        parse_spy = mocker.spy(jinja2.Environment, "parse")
        result = await validate_bundle(mthds_contents=[_LLM_MTHDS])
        assert result.dry_run_result
        prompt_parses = [call for call in parse_spy.call_args_list if _PROMPT_MARKER in str(call.args[1])]
        # One shared parse for every reading, and at most one more for each compile of the render.
        assert 1 <= len(prompt_parses) <= 3
