"""An absence is written as the standard's absence document wherever a memory or a result is written, and reads back from it."""

import pytest
from mthds.protocol.absence import AbsenceDocument
from mthds.protocol.problem.registry import CoreCode
from pydantic import ValidationError

from pipelex.core.memory.absence import AbsenceKind, AbsenceRecord
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.errors.problem import PipelexProblem, ProblemView, make_problem
from pipelex.pipe_operators.func.exceptions import PipeFuncRaisedError


@pytest.mark.builds_problems_without_required_params(reason="builds an operator's problem from an error made by hand")
class TestAbsenceDocuments:
    """An absence is written as the standard's absence document, and read back from it."""

    def _failed_problem(self) -> PipelexProblem:
        return make_problem(code=CoreCode.PIPE_FUNCTION_RAISED, view=ProblemView.CALLER, params={"pipe": "draw", "function": "draw_visual"})

    def _failed(self) -> AbsenceRecord:
        problem = self._failed_problem().without_status()
        assert problem.detail is not None
        return AbsenceRecord(variable_name="visual", kind=AbsenceKind.FAILED, reason=problem.detail, producing_pipe="draw", problem=problem)

    def test_a_member_with_no_value_is_left_out(self):
        record = AbsenceRecord(variable_name="notes", kind=AbsenceKind.NOT_PROVIDED, reason="omitted")
        assert record.as_document() == {"_absent": True, "variable_name": "notes", "kind": "not_provided", "reason": "omitted"}

    def test_a_chain_is_the_standards_document_and_reads_back(self):
        skipped = AbsenceRecord(
            variable_name="sheet",
            kind=AbsenceKind.SKIPPED,
            reason="skipped because 'visual' is absent",
            producing_pipe="write",
            upstream=self._failed(),
        )
        document = skipped.as_document()

        AbsenceDocument.model_validate(document)
        assert "_absent" not in document["upstream"]
        assert "status" not in document["upstream"]["problem"]
        assert AbsenceRecord.model_validate(document) == skipped
        assert AbsenceRecord.model_validate(skipped.model_dump(mode="json")) == skipped

    def test_the_form_an_earlier_version_wrote_reads_back(self):
        """Its unset members were written as `null`, with no `_absent`."""
        record = AbsenceRecord.model_validate(
            {"variable_name": "notes", "kind": "not_provided", "reason": "omitted", "producing_pipe": None, "upstream": None}
        )
        assert record == AbsenceRecord(variable_name="notes", kind=AbsenceKind.NOT_PROVIDED, reason="omitted")

    def test_a_problem_belongs_to_a_failure_alone(self):
        failed = self._failed()
        with pytest.raises(ValidationError, match="needs 'problem'"):
            AbsenceRecord(variable_name="visual", kind=AbsenceKind.FAILED, reason="failed")
        with pytest.raises(ValidationError, match="has no 'problem'"):
            AbsenceRecord(variable_name="visual", kind=AbsenceKind.DECLARED_ABSENT, reason="none", problem=failed.problem)

    def test_a_problem_an_operator_alone_reads_is_refused(self):
        for problem in (
            self._failed_problem().with_members(status=422),
            PipeFuncRaisedError("raised").to_problem(view=ProblemView.OPERATOR).without_status(),
        ):
            with pytest.raises(ValidationError, match="caller's view and has no status"):
                AbsenceRecord(variable_name="visual", kind=AbsenceKind.FAILED, reason="failed", problem=problem)

    def test_a_dumped_memory_writes_its_absences_as_documents(self):
        working_memory = WorkingMemory()
        working_memory.record_new_main_absence(self._failed())

        dumped = working_memory.model_dump(mode="json")

        assert dumped["absences"]["visual"] == self._failed().as_document()
        assert WorkingMemory.model_validate(dumped).absences == working_memory.absences

    def test_a_snapshot_puts_back_what_the_memory_held(self):
        working_memory = WorkingMemory()
        before = StuffFactory.make_from_str("before", name="topic")
        working_memory.set_new_main_stuff(before, name="topic")
        snapshot = working_memory.take_snapshot()

        working_memory.set_new_main_stuff(StuffFactory.make_from_str("after", name="draft"), name="draft")
        working_memory.set_stuff(name="topic", stuff=StuffFactory.make_from_str("changed", name="topic"))
        working_memory.record_absence(self._failed())
        working_memory.restore_snapshot(snapshot)

        assert working_memory.root == {"topic": before}
        assert working_memory.get_main_stuff() == before
        assert working_memory.absences == {}
