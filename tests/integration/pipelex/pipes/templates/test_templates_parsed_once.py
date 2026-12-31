"""A pipe's templates are parsed when it is loaded, and not again by each step that runs it."""

from collections.abc import Callable, Generator

import jinja2
import pytest
from pydantic import ValidationError
from pytest_mock import MockerFixture

from pipelex.interpreter_hub import get_library_manager, get_required_entry_pipe
from pipelex.mthds_parsing.handle_pipe_errors import extract_wrapped_pipe_validation_error
from pipelex.mthds_parsing.parser import MthdsParser
from pipelex.pipe_operators.compose.pipe_compose import PipeCompose
from pipelex.pipe_run.pipe_job import PipeJob
from pipelex.tools.jinja2.jinja2_parsing import trusting_authored_templates
from pipelex.validation_error_types import PipeValidationErrorType
from tests.integration.pipelex.fixtures.pipe_job_helpers import build_pipe_job, pipe_job_from_library
from tests.integration.pipelex.pipes.operator.pipe_judge.cases import PipeJudgeLoadCases

_BUNDLE = """
domain = "templates_parsed_once"
description = "One step of each kind that renders a template"

[concept.Card]
description = "A card"

[concept.Card.structure]
title = { type = "text", description = "The title", required = true }

[concept.Folder]
description = "A folder of one card"

[concept.Folder.structure]
label = { type = "text", description = "The label", required = true }
card = { type = "concept", concept_ref = "Card", description = "The card", required = true }

[pipe.compose_text]
type = "PipeCompose"
description = "Write a line"
inputs = { subject = "Text" }
output = "Text"
template = "About $subject and {{ subject.text.upper() }}"

[pipe.compose_folder]
type = "PipeCompose"
description = "Fill a folder"
inputs = { subject = "Text" }
output = "Folder"

[pipe.compose_folder.construct]
label = { template = "On $subject" }

[pipe.compose_folder.construct.card]
title = { template = "Card of {{ subject.text }}" }

[pipe.write]
type = "PipeLLM"
description = "Write a text"
inputs = { subject = "Text" }
output = "Text"
system_prompt = "You know {{ subject.text }}"
prompt = "Write about $subject"

[pipe.search]
type = "PipeSearch"
description = "Search the web"
inputs = { subject = "Text" }
output = "SearchResult"
prompt = "Find $subject"

[pipe.paint]
type = "PipeImgGen"
description = "Paint a picture"
inputs = { subject = "Text" }
output = "Image"
prompt = "Paint $subject"
negative_prompt = "Nothing like {{ subject.text }}"

[pipe.judge]
type = "PipeJudge"
description = "Judge a text"
inputs = { subject = "Text" }
output = "YesNo"
prompt = "The text: $subject"
question = "Is {{ subject.text }} long?"
model = "JUDGMENT_MODEL"

[pipe.print_page]
type = "PipeDocGen"
description = "Print a page"
inputs = { subject = "Text" }
output = "Document"
format = "pdf"
filename = "{{ subject.text }}.pdf"

[pipe.speak]
type = "PipeSpeechGen"
description = "Say a text"
inputs = { subject = "Text" }
output = "Audio"
model = "$speech-narration"
text = "Hear about $subject"
"""


def _load(library_id: str) -> None:
    blueprint = MthdsParser.make_pipelex_bundle_blueprint(mthds_content=_BUNDLE.replace("JUDGMENT_MODEL", PipeJudgeLoadCases.JUDGMENT_MODEL))
    get_library_manager().load_from_blueprints(library_id=library_id, blueprints=[blueprint])


def _reload(library_id: str) -> None:
    with trusting_authored_templates():
        _load(library_id)


class TestTemplatesParsedOnce:
    @pytest.fixture
    def compose_job(self) -> Generator[PipeJob, None, None]:
        yield from pipe_job_from_library(_load, pipe_code="compose_text")

    @pytest.mark.parametrize("pipe_code", ["compose_text", "compose_folder", "write", "search", "paint", "judge", "print_page", "speak"])
    @pytest.mark.parametrize("load", [_load, _reload])
    def test_the_steps_running_a_pipe_parse_its_templates_no_more(self, mocker: MockerFixture, load: Callable[[str], None], pipe_code: str) -> None:
        for first_job in pipe_job_from_library(load, pipe_code=pipe_code):
            pipe = first_job.pipe
            assert pipe.required_variables() == {"subject"}
            parse_spy = mocker.spy(jinja2.Environment, "parse")
            for _ in range(3):
                assert build_pipe_job(pipe=pipe, library_crate=None).pipe is pipe
                assert pipe.required_variables() == {"subject"}
            assert parse_spy.call_count == 0

    def test_a_changed_copy_is_checked_when_a_step_runs_it(self, compose_job: PipeJob) -> None:
        pipe = get_required_entry_pipe(pipe_code="compose_text")
        assert isinstance(pipe, PipeCompose)
        assert build_pipe_job(pipe=pipe.model_copy(update={"template": "Of $subject"}), library_crate=None)

        changed = pipe.model_copy(update={"template": "{{ subject._stuff }}"})
        with pytest.raises(ValidationError) as exc_info:
            build_pipe_job(pipe=changed, library_crate=None)

        wrapped = extract_wrapped_pipe_validation_error(exc_info.value.errors()[0])
        assert wrapped is not None
        assert wrapped.error_type == PipeValidationErrorType.TEMPLATE_PRIVATE_NAME
        # The pipe it was copied from is still one its load checked.
        assert build_pipe_job(pipe=pipe, library_crate=None).pipe is compose_job.pipe
