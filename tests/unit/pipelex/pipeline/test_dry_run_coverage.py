import random
from collections.abc import Callable, Sequence
from typing import Any

import pytest
from pytest_mock import MockerFixture

from pipelex.base_exceptions import ValidationErrorCategory, ValidationErrorItem
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.absence import AbsenceKind, AbsenceRecord
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.stuffs.composite_content import CompositeContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.core.stuffs.text_content import TextContent
from pipelex.interpreter_hub import get_native_concept
from pipelex.pipe_run.dry_run_warning_collector import collecting_dry_run_warnings, report_dry_run_warning
from pipelex.pipe_run.pipe_run_params import PipeRunParams
from pipelex.pipe_run.pipe_run_params_factory import PipeRunParamsFactory
from pipelex.pipeline.dry_run_coverage import DryRunCoverage, PipeReachWalk, ordered_callers_first, pipes_reached_from
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.validation_error_types import TemplateCheckErrorType


def _pipe(mocker: MockerFixture, *, pipe_ref: str, needs: tuple[str, ...] = ("draft",), runs: tuple[str, ...] = ()) -> Any:
    pipe = mocker.MagicMock(name=pipe_ref)
    pipe.pipe_ref = pipe_ref
    pipe.visit_key = f"{pipe_ref}@{id(pipe):x}"
    pipe.needed_inputs.return_value.declared_names = list(needs)
    pipe.pipe_dependencies.return_value = set(runs)
    return pipe


def _text_memory(*, name: str = "draft", text: str = "a draft") -> WorkingMemory:
    return WorkingMemoryFactory.make_from_single_stuff(StuffFactory.make_from_str(text, name=name))


def _texts_memory(*texts: str) -> WorkingMemory:
    content = ListContent[TextContent](items=[TextContent(text=text) for text in texts])
    stuff = StuffFactory.make_stuff(get_native_concept(NativeConceptCode.TEXT), content=content, name="draft")
    return WorkingMemoryFactory.make_from_single_stuff(stuff)


def _composite_memory(**components: TextContent) -> WorkingMemory:
    stuff = StuffFactory.make_stuff(get_native_concept(NativeConceptCode.COMPOSITE), content=CompositeContent(**components), name="draft")
    return WorkingMemoryFactory.make_from_single_stuff(stuff)


def _dry_params(**kwargs: Any) -> PipeRunParams:
    return PipeRunParamsFactory.make_run_params(pipe_run_mode=PipeRunMode.DRY, **kwargs)


def _ordered_by_separate_walks(*, pipes: Sequence[Any]) -> list[Any]:
    """The pipes, callers first, by a walk of its own from each pipe no other one names, then the pipes left."""
    called_refs = {pipe_ref for pipe in pipes for pipe_ref in pipe.pipe_dependencies() if pipe_ref != pipe.pipe_ref}
    ordered: list[Any] = []
    for pipe in pipes:
        if pipe.pipe_ref in called_refs:
            continue
        for reached in pipes_reached_from(main_pipe=pipe, pipes=pipes):
            ordered.extend(listed for listed in pipes if listed.pipe_ref == reached.pipe_ref and listed not in ordered)
    ordered.extend(pipe for pipe in pipes if pipe not in ordered)
    return ordered


def _warning(*, message: str) -> ValidationErrorItem:
    return ValidationErrorItem(
        category=ValidationErrorCategory.DRY_RUN,
        error_type=TemplateCheckErrorType.TEMPLATE_CHECK_WARNING,
        pipe_code="print_invoice",
        domain_code="invoicing",
        template_file="invoice.xlsx",
        message=message,
    )


class TestDryRunCoverage:
    @pytest.fixture(autouse=True)
    def _native_concepts(self, load_empty_library: Callable[[], str]) -> None:
        """A list of texts is made of the native `Text` concept, which a loaded library holds."""
        load_empty_library()

    def test_runs_on_inputs_of_the_same_concept_and_shape_share_a_signature(self, mocker: MockerFixture) -> None:
        """The text itself changes nothing a dry run finds, and neither do a list's item values."""
        coverage = DryRunCoverage()
        pipe = _pipe(mocker, pipe_ref="desk.polish")

        assert coverage.signature_of(pipe=pipe, working_memory=_text_memory(text="one"), pipe_run_params=_dry_params()) == coverage.signature_of(
            pipe=pipe, working_memory=_text_memory(text="another"), pipe_run_params=_dry_params()
        )
        assert coverage.signature_of(pipe=pipe, working_memory=_texts_memory("one", "two"), pipe_run_params=_dry_params()) == coverage.signature_of(
            pipe=pipe, working_memory=_texts_memory("three", "four"), pipe_run_params=_dry_params()
        )

    def test_a_list_of_another_length_is_another_signature(self, mocker: MockerFixture) -> None:
        """A template may index a list, so a run on three items proves nothing about a run on two."""
        coverage = DryRunCoverage()
        pipe = _pipe(mocker, pipe_ref="desk.polish")

        assert coverage.signature_of(pipe=pipe, working_memory=_texts_memory("one", "two"), pipe_run_params=_dry_params()) != coverage.signature_of(
            pipe=pipe, working_memory=_texts_memory("one", "two", "three"), pipe_run_params=_dry_params()
        )

    def test_composites_holding_other_components_are_other_signatures(self, mocker: MockerFixture) -> None:
        """A composite keeps its components as extra fields, which a template reads as much as declared ones."""
        coverage = DryRunCoverage()
        pipe = _pipe(mocker, pipe_ref="desk.polish")

        full = coverage.signature_of(
            pipe=pipe,
            working_memory=_composite_memory(summary=TextContent(text="a summary"), notes=TextContent(text="notes")),
            pipe_run_params=_dry_params(),
        )
        same_shape = coverage.signature_of(
            pipe=pipe,
            working_memory=_composite_memory(notes=TextContent(text="other"), summary=TextContent(text="other")),
            pipe_run_params=_dry_params(),
        )
        partial = coverage.signature_of(
            pipe=pipe, working_memory=_composite_memory(summary=TextContent(text="a summary")), pipe_run_params=_dry_params()
        )
        empty = coverage.signature_of(pipe=pipe, working_memory=_composite_memory(), pipe_run_params=_dry_params())

        assert full == same_shape
        assert len({full, partial, empty}) == 3

    @pytest.mark.parametrize(
        ("other_memory_kind", "other_params"),
        [
            ("a_list", {}),
            ("an_empty_list", {}),
            ("nothing", {}),
            ("a_text", {"params": {"_nb_output": 3}}),
            ("a_text", {"dynamic_output_concept_ref": "desk.Summary"}),
        ],
        ids=["a_list", "an_empty_list", "nothing", "extra_params", "dynamic_output"],
    )
    def test_another_input_shape_or_run_setting_is_another_signature(
        self, mocker: MockerFixture, other_memory_kind: str, other_params: dict[str, Any]
    ) -> None:
        memory_makers: dict[str, Callable[[], WorkingMemory]] = {
            "a_list": lambda: _texts_memory("one"),
            "an_empty_list": _texts_memory,
            "nothing": WorkingMemoryFactory.make_empty,
            "a_text": _text_memory,
        }
        other_memory = memory_makers[other_memory_kind]()
        coverage = DryRunCoverage()
        pipe = _pipe(mocker, pipe_ref="desk.polish")

        signature = coverage.signature_of(pipe=pipe, working_memory=_text_memory(), pipe_run_params=_dry_params())
        other_signature = coverage.signature_of(pipe=pipe, working_memory=other_memory, pipe_run_params=_dry_params(**other_params))

        assert other_signature != signature

    def test_a_recorded_absence_is_told_from_a_missing_input(self, mocker: MockerFixture) -> None:
        coverage = DryRunCoverage()
        pipe = _pipe(mocker, pipe_ref="desk.polish")
        absent_memory = WorkingMemoryFactory.make_empty()
        absent_memory.record_absence(AbsenceRecord(variable_name="draft", kind=AbsenceKind.DECLARED_ABSENT, reason="no draft"))

        absent = coverage.signature_of(pipe=pipe, working_memory=absent_memory, pipe_run_params=_dry_params())
        missing = coverage.signature_of(pipe=pipe, working_memory=WorkingMemoryFactory.make_empty(), pipe_run_params=_dry_params())

        assert absent.inputs == ("draft=absent",)
        assert missing.inputs == ("draft=missing",)

    def test_a_run_that_returns_is_recorded_with_its_subtree_s_warnings(self, mocker: MockerFixture) -> None:
        coverage = DryRunCoverage()
        pipe = _pipe(mocker, pipe_ref="desk.polish")
        signature = coverage.signature_of(pipe=pipe, working_memory=_text_memory(), pipe_run_params=_dry_params())
        found_before = _warning(message="Found before the run")
        found_inside = _warning(message="Found inside the run")

        with collecting_dry_run_warnings():
            report_dry_run_warning(warning=found_before)
            with coverage.watch(pipe=pipe, working_memory=_text_memory(), pipe_run_params=_dry_params()):
                report_dry_run_warning(warning=found_inside)

        assert coverage.succeeded_warnings(signature=signature) == [found_inside]
        assert coverage.has_succeeded_runs_of(pipe=pipe) is True
        assert coverage.executions[signature] == 1

    def test_a_run_that_raises_is_counted_but_never_recorded(self, mocker: MockerFixture) -> None:
        coverage = DryRunCoverage()
        pipe = _pipe(mocker, pipe_ref="desk.polish")
        signature = coverage.signature_of(pipe=pipe, working_memory=_text_memory(), pipe_run_params=_dry_params())

        def run_that_fails() -> None:
            with coverage.watch(pipe=pipe, working_memory=_text_memory(), pipe_run_params=_dry_params()):
                msg = "the run failed"
                raise RuntimeError(msg)

        with pytest.raises(RuntimeError, match="the run failed"):
            run_that_fails()

        assert coverage.succeeded_warnings(signature=signature) is None
        assert coverage.has_succeeded_runs_of(pipe=pipe) is False
        assert coverage.executions[signature] == 1

    def test_a_forgotten_success_is_no_longer_taken(self, mocker: MockerFixture) -> None:
        """A root run that failed a root-only check after its pipe returned leaves no success for a later root to take."""
        coverage = DryRunCoverage()
        pipe = _pipe(mocker, pipe_ref="desk.polish")
        signature = coverage.signature_of(pipe=pipe, working_memory=_text_memory(), pipe_run_params=_dry_params())
        other_signature = coverage.signature_of(pipe=pipe, working_memory=_texts_memory("one"), pipe_run_params=_dry_params())
        with coverage.watch(pipe=pipe, working_memory=_text_memory(), pipe_run_params=_dry_params()):
            pass
        with coverage.watch(pipe=pipe, working_memory=_texts_memory("one"), pipe_run_params=_dry_params()):
            pass

        coverage.forget(signature=signature)

        assert coverage.succeeded_warnings(signature=signature) is None
        assert coverage.has_succeeded_runs_of(pipe=pipe) is True
        coverage.forget(signature=other_signature)
        assert coverage.has_succeeded_runs_of(pipe=pipe) is False
        assert coverage.executions[signature] == 1

    def test_an_entry_point_s_pass_proves_the_pipes_it_ran_successfully_whatever_their_inputs(self, mocker: MockerFixture) -> None:
        """A pipe is proven once its pass is over, on any of the inputs it ran on, with the warnings of every run of it."""
        coverage = DryRunCoverage()
        polish = _pipe(mocker, pipe_ref="desk.polish")
        archive = _pipe(mocker, pipe_ref="desk.archive")
        found_on_one = _warning(message="Found on one draft")
        found_on_two = _warning(message="Found on two drafts")

        with collecting_dry_run_warnings():
            with coverage.watch(pipe=polish, working_memory=_texts_memory("one"), pipe_run_params=_dry_params()):
                report_dry_run_warning(warning=found_on_one)
            with coverage.watch(pipe=polish, working_memory=_texts_memory("one", "two"), pipe_run_params=_dry_params()):
                report_dry_run_warning(warning=found_on_two)
                report_dry_run_warning(warning=found_on_one)

        assert coverage.is_proven(pipe=polish) is False
        coverage.prove_succeeded_runs()
        assert coverage.is_proven(pipe=polish) is True
        assert coverage.proven_pipe_refs == {"desk.polish"}
        assert coverage.proven_warnings(pipe=polish) == [found_on_one, found_on_two]

        # A run that succeeds after the pass is over proves nothing until the next entry point's pass ends.
        with coverage.watch(pipe=archive, working_memory=_text_memory(), pipe_run_params=_dry_params()):
            pass
        assert coverage.is_proven(pipe=archive) is False

    def test_a_dependency_s_pipe_of_the_same_ref_proves_nothing_of_the_consumer_s(self, mocker: MockerFixture) -> None:
        """Two pipes of the same `domain.code`, a consumer's and a dependency package's, are two pipes to the coverage."""
        coverage = DryRunCoverage()
        consumer_pipe = _pipe(mocker, pipe_ref="legal.summarize")
        dependency_pipe = _pipe(mocker, pipe_ref="legal.summarize")

        with coverage.watch(pipe=dependency_pipe, working_memory=_text_memory(), pipe_run_params=_dry_params()):
            pass
        coverage.prove_succeeded_runs()

        assert coverage.has_succeeded_runs_of(pipe=dependency_pipe) is True
        assert coverage.is_proven(pipe=dependency_pipe) is True
        assert coverage.has_succeeded_runs_of(pipe=consumer_pipe) is False
        assert coverage.is_proven(pipe=consumer_pipe) is False
        assert consumer_pipe.visit_key not in coverage.run_pipe_keys
        consumer_signature = coverage.signature_of(pipe=consumer_pipe, working_memory=_text_memory(), pipe_run_params=_dry_params())
        assert coverage.succeeded_warnings(signature=consumer_signature) is None

    def test_values_nested_past_the_read_depth_never_share_a_signature(self, mocker: MockerFixture) -> None:
        """A shape left unread is unique, even for a value made after an earlier one was freed at the same address."""
        coverage = DryRunCoverage()
        pipe = _pipe(mocker, pipe_ref="desk.polish")

        def deep_memory() -> WorkingMemory:
            nested: Any = TextContent(text="leaf")
            for _ in range(20):
                nested = ListContent[Any](items=[nested])
            stuff = StuffFactory.make_stuff(get_native_concept(NativeConceptCode.TEXT), content=nested, name="draft")
            return WorkingMemoryFactory.make_from_single_stuff(stuff)

        first = coverage.signature_of(pipe=pipe, working_memory=deep_memory(), pipe_run_params=_dry_params())
        second = coverage.signature_of(pipe=pipe, working_memory=deep_memory(), pipe_run_params=_dry_params())

        assert first != second

    def test_reach_follows_the_pipes_a_controller_names_once_each(self, mocker: MockerFixture) -> None:
        main = _pipe(mocker, pipe_ref="desk.main", runs=("desk.step_b", "desk.step_a", "other->pkg.step"))
        step_a = _pipe(mocker, pipe_ref="desk.step_a", runs=("desk.leaf",))
        step_b = _pipe(mocker, pipe_ref="desk.step_b", runs=("desk.leaf",))
        leaf = _pipe(mocker, pipe_ref="desk.leaf")
        unused = _pipe(mocker, pipe_ref="desk.unused", runs=("desk.leaf",))
        pipes = [leaf, unused, step_b, step_a, main]

        reached = pipes_reached_from(main_pipe=main, pipes=pipes)

        assert [pipe.pipe_ref for pipe in reached] == ["desk.main", "desk.step_a", "desk.leaf", "desk.step_b"]
        assert [pipe.pipe_ref for pipe in ordered_callers_first(pipes)] == ["desk.unused", "desk.leaf", "desk.main", "desk.step_a", "desk.step_b"]

    def test_callers_come_before_the_pipes_they_run(self, mocker: MockerFixture) -> None:
        shorten = _pipe(mocker, pipe_ref="lib.shorten")
        translate = _pipe(mocker, pipe_ref="lib.translate")
        translate_then_shorten = _pipe(mocker, pipe_ref="lib.translate_then_shorten", runs=("lib.translate", "lib.shorten"))

        ordered = ordered_callers_first([shorten, translate, translate_then_shorten])

        assert [pipe.pipe_ref for pipe in ordered] == ["lib.translate_then_shorten", "lib.shorten", "lib.translate"]

    def test_the_walk_of_several_entry_points_goes_through_each_pipe_once(self, mocker: MockerFixture) -> None:
        shared = [_pipe(mocker, pipe_ref=f"desk.shared_{index}", runs=(f"desk.shared_{index + 1}",)) for index in range(20)]
        roots = [_pipe(mocker, pipe_ref=f"desk.root_{index}", runs=("desk.shared_0",)) for index in range(10)]
        pipes = [*roots, *shared]
        walk = PipeReachWalk(pipes=pipes)

        newly_reached = [[pipe.pipe_ref for pipe in walk.newly_reached_from(entry_pipe=root)] for root in roots]

        assert newly_reached[0] == ["desk.root_0", *(pipe.pipe_ref for pipe in shared)]
        assert newly_reached[1:] == [[root.pipe_ref] for root in roots[1:]]
        assert [pipe.pipe_dependencies.call_count for pipe in pipes] == [1] * len(pipes)

    def test_the_order_is_the_one_a_walk_from_each_uncalled_pipe_gives(self, mocker: MockerFixture) -> None:
        """Whatever the pipes run, callers in a loop and pipes sharing a ref included."""
        generator = random.Random(11)
        for _ in range(60):
            nb_pipes = generator.randrange(1, 9)
            refs = [f"desk.pipe_{generator.randrange(8)}" for _ in range(nb_pipes)]
            pipes = [_pipe(mocker, pipe_ref=ref, runs=tuple(generator.sample(refs, generator.randrange(min(nb_pipes, 3))))) for ref in refs]

            assert [id(pipe) for pipe in ordered_callers_first(pipes)] == [id(pipe) for pipe in _ordered_by_separate_walks(pipes=pipes)]

    def test_ending_a_pass_proves_what_succeeded_since_the_last_one(self, mocker: MockerFixture) -> None:
        """A success taken back before its pass ends proves nothing, and one proven earlier stays proven."""
        coverage = DryRunCoverage()
        polish = _pipe(mocker, pipe_ref="desk.polish")
        archive = _pipe(mocker, pipe_ref="desk.archive")
        for pipe in (polish, archive):
            with coverage.watch(pipe=pipe, working_memory=_text_memory(), pipe_run_params=_dry_params()):
                pass
        archive_signature = coverage.signature_of(pipe=archive, working_memory=_text_memory(), pipe_run_params=_dry_params())
        coverage.forget(signature=archive_signature)
        coverage.prove_succeeded_runs()

        assert (coverage.is_proven(pipe=polish), coverage.is_proven(pipe=archive)) == (True, False)
        assert coverage.has_succeeded_runs_of(pipe=archive) is False

        with coverage.watch(pipe=archive, working_memory=_texts_memory("one", "two"), pipe_run_params=_dry_params()):
            pass
        coverage.prove_succeeded_runs()

        assert coverage.proven_pipe_refs == {"desk.polish", "desk.archive"}
