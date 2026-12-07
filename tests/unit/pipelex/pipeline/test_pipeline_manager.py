"""Unit tests for ``PipelineManager`` per-run entry lifecycle.

Pins the two-sided contract around explicit ``pipeline_run_id`` reuse:

- Serial resubmission: once a run's entry is removed (the runner's ``finally`` does this
  after every run), re-registering the same ``pipeline_run_id`` succeeds.
- Concurrent duplicate: while a run's entry is registered, ``add_new_pipeline`` with the
  same caller and the same ``pipeline_run_id`` raises, so one id names at most one live run of a
  caller in a process. What a run holds in the process, its library and its graph tracer, is keyed
  by the execution key ``pipeline_run_setup`` mints, never by the id.
- One id per caller: a run id names a run only among its caller's runs, so another caller's run
  under the same id registers beside it, and each run's entry is removed on its own.
"""

import pytest

from pipelex.errors.problem import ProblemView
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.pipeline.exceptions import PipelineManagerAlreadyExistsError
from pipelex.pipeline.pipeline_manager import PipelineManager

_CALLER = "caller-a"
_OTHER_CALLER = "caller-b"


class TestPipelineManagerRemoval:
    def test_remove_then_resubmit_same_run_id_succeeds(self) -> None:
        """Serial resubmission: after removal, the same ``pipeline_run_id`` registers again."""
        manager = PipelineManager()
        manager.add_new_pipeline(pipe_code="some_pipe", user_id=_CALLER, pipeline_run_id="run-1")
        manager.remove_pipeline(user_id=_CALLER, pipeline_run_id="run-1")
        pipeline = manager.add_new_pipeline(pipe_code="some_pipe", user_id=_CALLER, pipeline_run_id="run-1")
        assert pipeline.pipeline_run_id == "run-1"

    def test_remove_is_tolerant_of_absent_key(self) -> None:
        """Removal of an unregistered id is a no-op — the entry may legitimately be absent
        when setup failed before the registration committed.
        """
        manager = PipelineManager()
        manager.remove_pipeline(user_id=_CALLER, pipeline_run_id="never-registered")

    def test_remove_only_targets_the_given_run(self) -> None:
        manager = PipelineManager()
        manager.add_new_pipeline(pipe_code="some_pipe", user_id=_CALLER, pipeline_run_id="run-1")
        manager.add_new_pipeline(pipe_code="some_pipe", user_id=_CALLER, pipeline_run_id="run-2")
        manager.remove_pipeline(user_id=_CALLER, pipeline_run_id="run-1")
        assert manager.get_optional_pipeline(user_id=_CALLER, pipeline_run_id="run-1") is None
        assert manager.get_optional_pipeline(user_id=_CALLER, pipeline_run_id="run-2") is not None

    def test_concurrent_duplicate_still_raises(self) -> None:
        """While the first run's entry is live, the same ``pipeline_run_id`` must collide
        loudly (see module docstring).
        """
        manager = PipelineManager()
        manager.add_new_pipeline(pipe_code="some_pipe", user_id=_CALLER, pipeline_run_id="run-1")
        with pytest.raises(PipelineManagerAlreadyExistsError) as raised:
            manager.add_new_pipeline(pipe_code="some_pipe", user_id=_CALLER, pipeline_run_id="run-1")

        # The run id its code declares names the run that holds it, in the sentence the caller reads.
        problem = raised.value.to_problem(view=ProblemView.CALLER)
        assert problem.code == PipelexErrorCode.RUN_ALREADY_EXISTS
        assert problem.params is not None
        assert problem.params.as_wire() == {"pipeline_run_id": "run-1"}
        assert problem.detail == "A run with the id 'run-1' already exists."


class TestPipelineManagerPerCaller:
    def test_another_caller_registers_the_same_run_id(self) -> None:
        manager = PipelineManager()
        first = manager.add_new_pipeline(pipe_code="some_pipe", user_id=_CALLER, pipeline_run_id="run-1")
        second = manager.add_new_pipeline(pipe_code="some_pipe", user_id=_OTHER_CALLER, pipeline_run_id="run-1")

        # Each run keeps the id its caller chose.
        assert first.pipeline_run_id == "run-1"
        assert second.pipeline_run_id == "run-1"
        assert manager.get_optional_pipeline(user_id=_CALLER, pipeline_run_id="run-1") is first
        assert manager.get_optional_pipeline(user_id=_OTHER_CALLER, pipeline_run_id="run-1") is second

    def test_the_same_caller_is_still_refused_its_own_run_id(self) -> None:
        manager = PipelineManager()
        manager.add_new_pipeline(pipe_code="some_pipe", user_id=_CALLER, pipeline_run_id="run-1")
        manager.add_new_pipeline(pipe_code="some_pipe", user_id=_OTHER_CALLER, pipeline_run_id="run-1")

        with pytest.raises(PipelineManagerAlreadyExistsError):
            manager.add_new_pipeline(pipe_code="some_pipe", user_id=_OTHER_CALLER, pipeline_run_id="run-1")

    def test_removing_one_callers_run_keeps_the_others(self) -> None:
        manager = PipelineManager()
        manager.add_new_pipeline(pipe_code="some_pipe", user_id=_CALLER, pipeline_run_id="run-1")
        manager.add_new_pipeline(pipe_code="some_pipe", user_id=_OTHER_CALLER, pipeline_run_id="run-1")

        manager.remove_pipeline(user_id=_CALLER, pipeline_run_id="run-1")

        assert manager.get_optional_pipeline(user_id=_CALLER, pipeline_run_id="run-1") is None
        assert manager.get_optional_pipeline(user_id=_OTHER_CALLER, pipeline_run_id="run-1") is not None
