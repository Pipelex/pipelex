from collections import Counter
from collections.abc import Callable
from typing import Any

import pytest
from mthds.protocol.problem.registry import CoreCode

from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.interpreter_hub import get_concept_library, get_library_manager, get_pipe_router
from pipelex.libraries.exceptions import LibraryLoadingError
from pipelex.mthds_parsing.parser import MthdsParser
from pipelex.pipe_controllers.pipe_controller import PipeController
from pipelex.pipe_machinery.pipe_abstract import PipeAbstract
from pipelex.pipe_run.located_failure import find_root_fault
from pipelex.pipe_run.pipe_job_factory import PipeJobFactory
from pipelex.pipe_run.pipe_run_params_factory import PipeRunParamsFactory
from pipelex.pipeline.exceptions import PipeLoopTurnLimitError
from pipelex.system.job_metadata import JobMetadata
from pipelex.system.pipe_run_mode import PipeRunMode

_HEADER = 'domain = "invented_loops"\ndescription = "Invented loops of pipes calling each other"\n'

# A draft is written, then a review either sends it round again or publishes it.
_SEQUENCE_LOOP = """
[pipe.draft_loop]
type = "PipeSequence"
description = "Writes a draft, then has it reviewed"
inputs = { topic = "Text" }
output = "Text"
steps = [
  { pipe = "write_draft", result = "draft" },
  { pipe = "review_draft", result = "reviewed" },
]

[pipe.write_draft]
type = "PipeCompose"
description = "Writes a draft about the topic"
inputs = { topic = "Text" }
output = "Text"
template = "A draft about $topic"

[pipe.review_draft]
type = "PipeCondition"
description = "Sends the draft round again, or publishes it"
inputs = { topic = "Text", draft = "Text" }
output = "Text"
expression = "'again'"
default_outcome = "publish_draft"

[pipe.review_draft.outcomes]
again = "draft_loop"

[pipe.publish_draft]
type = "PipeCompose"
description = "Publishes the draft"
inputs = { draft = "Text" }
output = "Text"
template = "Published: $draft"
"""

# A parallel's branch is a condition that runs the parallel again, or writes a draft.
_PARALLEL_LOOP = """
[pipe.fan_loop]
type = "PipeParallel"
description = "Runs its one branch"
inputs = { topic = "Text" }
output = "Composite"
add_each_output = true
branches = [
  { pipe = "fan_choice", result = "choice" },
]

[pipe.fan_choice]
type = "PipeCondition"
description = "Runs the parallel again, or writes a draft"
inputs = { topic = "Text" }
output = "Anything"
expression = "'again'"
default_outcome = "write_draft"

[pipe.fan_choice.outcomes]
again = "fan_loop"

[pipe.write_draft]
type = "PipeCompose"
description = "Writes a draft about the topic"
inputs = { topic = "Text" }
output = "Text"
template = "A draft about $topic"
"""

# A batch's branch is a condition that runs the batch again over the same topics, or writes a draft about its topic.
_BATCH_LOOP = """
[pipe.batch_loop]
type = "PipeBatch"
description = "Runs its branch for each topic"
inputs = { topics = "Text[]" }
output = "Anything[]"
branch_pipe_code = "batch_choice"
input_list_name = "topics"
input_item_name = "topic"

[pipe.batch_choice]
type = "PipeCondition"
description = "Runs the batch again, or writes a draft"
inputs = { topics = "Text[]", topic = "Text" }
output = "Anything"
expression = "'again'"
default_outcome = "write_draft"

[pipe.batch_choice.outcomes]
again = "batch_loop"

[pipe.write_draft]
type = "PipeCompose"
description = "Writes a draft about the topic"
inputs = { topic = "Text" }
output = "Text"
template = "A draft about $topic"
"""

# A sequence runs itself again with no condition on the way: nothing can leave the loop.
_LOOP_WITHOUT_EXIT = """
[pipe.endless_loop]
type = "PipeSequence"
description = "Writes a draft, then runs itself again"
inputs = { topic = "Text" }
output = "Text"
steps = [
  { pipe = "write_draft", result = "draft" },
  { pipe = "endless_review", result = "reviewed" },
]

[pipe.endless_review]
type = "PipeSequence"
description = "Runs the loop again"
inputs = { topic = "Text" }
output = "Text"
steps = [
  { pipe = "endless_loop", result = "again" },
]

[pipe.write_draft]
type = "PipeCompose"
description = "Writes a draft about the topic"
inputs = { topic = "Text" }
output = "Text"
template = "A draft about $topic"
"""


# Two conditions send the run to each other, and either can leave by continuing: a loop made only of conditions.
_CONDITION_LOOP = """
[pipe.first_choice]
type = "PipeCondition"
description = "Asks the second choice, or continues"
inputs = { topic = "Text" }
output = "Text?"
expression_template = "{% if topic %}again{% else %}stop{% endif %}"
default_outcome = "continue"

[pipe.first_choice.outcomes]
again = "second_choice"

[pipe.second_choice]
type = "PipeCondition"
description = "Asks the first choice, or continues"
inputs = { topic = "Text" }
output = "Text?"
expression_template = "{% if topic %}again{% else %}stop{% endif %}"
default_outcome = "continue"

[pipe.second_choice.outcomes]
again = "first_choice"
"""

# A sequence named `review` runs another domain's pipe that shares its code: two pipes, and no loop.
_REVIEW_HEADER = 'domain = "legal"\ndescription = "Legal review"\n'
_REVIEW_CALLER = """
[pipe.review]
type = "PipeSequence"
description = "Runs the finance review"
inputs = { topic = "Text" }
output = "Text"
steps = [
  { pipe = "finance.review", result = "reviewed" },
]
"""
_FINANCE_HEADER = 'domain = "finance"\ndescription = "Finance review"\n'
_FINANCE_REVIEW = """
[pipe.review]
type = "PipeSequence"
description = "Writes the finance review"
inputs = { topic = "Text" }
output = "Text"
steps = [
  { pipe = "write_review", result = "written" },
]

[pipe.write_review]
type = "PipeCompose"
description = "Writes a review about the topic"
inputs = { topic = "Text" }
output = "Text"
template = "A review of $topic"
"""


def _load(*, library_id: str, bundle: str, pipe_code: str) -> PipeAbstract:
    blueprint = MthdsParser.make_pipelex_bundle_blueprint(mthds_content=_HEADER + bundle, mthds_source="loops.mthds")
    pipes = get_library_manager().load_from_blueprints(library_id=library_id, blueprints=[blueprint])
    return next(pipe for pipe in pipes if pipe.code == pipe_code)


def _topic_memory(*, with_topics: bool) -> WorkingMemory:
    pipeline_inputs: dict[str, Any] = {"topic": "loops"}
    if with_topics:
        pipeline_inputs["topics"] = ["loops", "turns"]
    return WorkingMemoryFactory.make_from_pipeline_inputs(pipeline_inputs, concept_provider=get_concept_library(), read_scope=None)


@pytest.mark.asyncio(loop_scope="class")
class TestPipeLoops:
    @pytest.mark.parametrize(
        ("bundle", "main_pipe_code", "with_topics"),
        [
            pytest.param(_SEQUENCE_LOOP, "draft_loop", False, id="sequence"),
            pytest.param(_PARALLEL_LOOP, "fan_loop", False, id="parallel"),
            pytest.param(_BATCH_LOOP, "batch_loop", True, id="batch"),
        ],
    )
    async def test_a_dry_run_follows_a_loop_with_a_way_out_once(
        self,
        load_empty_library: Callable[[], str],
        job_metadata: JobMetadata,
        monkeypatch: pytest.MonkeyPatch,
        bundle: str,
        main_pipe_code: str,
        with_topics: bool,
    ) -> None:
        """A loop through a condition that can leave it loads, and its dry run reaches the loop's start once more without dry-running it again."""
        main_pipe = _load(library_id=load_empty_library(), bundle=bundle, pipe_code=main_pipe_code)
        dry_runs: Counter[str] = Counter()
        loop_backs: Counter[str] = Counter()
        original_dry_run = PipeAbstract.dry_run_pipe
        original_loop_back = PipeController.dry_run_loop_back

        async def counting_dry_run(pipe: PipeAbstract, **kwargs: Any) -> Any:
            dry_runs[pipe.code] += 1
            return await original_dry_run(pipe, **kwargs)

        async def counting_loop_back(pipe: PipeController, **kwargs: Any) -> Any:
            loop_backs[pipe.code] += 1
            return await original_loop_back(pipe, **kwargs)

        monkeypatch.setattr(PipeAbstract, "dry_run_pipe", counting_dry_run)
        monkeypatch.setattr(PipeController, "dry_run_loop_back", counting_loop_back)

        await get_pipe_router().run(
            pipe_job=PipeJobFactory.make_pipe_job(
                pipe=main_pipe,
                pipe_run_params=PipeRunParamsFactory.make_run_params(pipe_run_mode=PipeRunMode.DRY),
                job_metadata=job_metadata,
                working_memory=_topic_memory(with_topics=with_topics),
            ),
        )

        # The loop's start is dry-run once on the path (once per batch item), and every call back to it closes the loop.
        assert loop_backs[main_pipe_code] >= 1
        assert set(loop_backs) == {main_pipe_code}
        assert dry_runs[main_pipe_code] == 1

    async def test_a_loop_no_condition_can_leave_is_refused_at_load(self, load_empty_library: Callable[[], str]) -> None:
        with pytest.raises(LibraryLoadingError) as exc_info:
            _load(library_id=load_empty_library(), bundle=_LOOP_WITHOUT_EXIT, pipe_code="endless_loop")
        assert find_root_fault(error=exc_info.value).own_error_code == CoreCode.METHOD_CYCLE  # type: ignore[union-attr]
        assert "endless_loop -> endless_review -> endless_loop" in str(exc_info.value)

    async def test_a_run_whose_loop_never_leaves_stops_at_the_turn_limit(
        self, load_empty_library: Callable[[], str], job_metadata: JobMetadata
    ) -> None:
        """A live run of a loop whose condition always goes round again stops at the turn limit, naming the loop and its turns."""
        main_pipe = _load(library_id=load_empty_library(), bundle=_SEQUENCE_LOOP, pipe_code="draft_loop")

        with pytest.raises(Exception) as exc_info:  # ruff: ignore[pytest-raises-too-broad] - the router wraps the refusal, which the root fault names
            await get_pipe_router().run(
                pipe_job=PipeJobFactory.make_pipe_job(
                    pipe=main_pipe,
                    pipe_run_params=PipeRunParamsFactory.make_run_params(pipe_run_mode=PipeRunMode.LIVE, max_loop_turns=3),
                    job_metadata=job_metadata,
                    working_memory=_topic_memory(with_topics=False),
                ),
            )

        root_fault = find_root_fault(error=exc_info.value)
        assert isinstance(root_fault, PipeLoopTurnLimitError)
        assert root_fault.problem_params() == {
            "pipe": "draft_loop",
            "loop": ["draft_loop", "review_draft", "draft_loop"],
            "turns": 4,
            "limit": 3,
        }
        assert "draft_loop -> review_draft -> draft_loop" in str(root_fault)

    async def test_a_loop_made_only_of_conditions_loads_and_reads_its_variables(self, load_empty_library: Callable[[], str]) -> None:
        """Two conditions sending the run to each other, each able to continue, load, and reading their variables ends."""
        first_choice = _load(library_id=load_empty_library(), bundle=_CONDITION_LOOP, pipe_code="first_choice")
        assert first_choice.required_variables() == {"topic"}

    async def test_another_domains_pipe_sharing_a_code_is_dry_run_and_closes_no_loop(
        self, load_empty_library: Callable[[], str], job_metadata: JobMetadata, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A pipe running another domain's pipe of the same code is not a loop: the other pipe is dry-run, steps included."""
        library_id = load_empty_library()
        blueprints = [
            MthdsParser.make_pipelex_bundle_blueprint(mthds_content=_FINANCE_HEADER + _FINANCE_REVIEW, mthds_source="finance.mthds"),
            MthdsParser.make_pipelex_bundle_blueprint(mthds_content=_REVIEW_HEADER + _REVIEW_CALLER, mthds_source="legal.mthds"),
        ]
        pipes = get_library_manager().load_from_blueprints(library_id=library_id, blueprints=blueprints)
        legal_review = next(pipe for pipe in pipes if pipe.pipe_ref == "legal.review")
        dry_runs: Counter[str] = Counter()
        loop_backs: Counter[str] = Counter()
        original_dry_run = PipeAbstract.dry_run_pipe
        original_loop_back = PipeController.dry_run_loop_back

        async def counting_dry_run(pipe: PipeAbstract, **kwargs: Any) -> Any:
            dry_runs[pipe.pipe_ref] += 1
            return await original_dry_run(pipe, **kwargs)

        async def counting_loop_back(pipe: PipeController, **kwargs: Any) -> Any:
            loop_backs[pipe.pipe_ref] += 1
            return await original_loop_back(pipe, **kwargs)

        monkeypatch.setattr(PipeAbstract, "dry_run_pipe", counting_dry_run)
        monkeypatch.setattr(PipeController, "dry_run_loop_back", counting_loop_back)

        await get_pipe_router().run(
            pipe_job=PipeJobFactory.make_pipe_job(
                pipe=legal_review,
                pipe_run_params=PipeRunParamsFactory.make_run_params(pipe_run_mode=PipeRunMode.DRY),
                job_metadata=job_metadata,
                working_memory=_topic_memory(with_topics=False),
            ),
        )

        assert not loop_backs
        assert dry_runs["finance.review"] == 1
        assert dry_runs["finance.write_review"] == 1
