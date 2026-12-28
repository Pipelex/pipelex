"""A mock depends on where it stands alone: not on the call, the thread, the process or the mocks built before it."""

import ast
import os
import subprocess  # ruff: ignore[suspicious-subprocess-import]
import sys
import textwrap
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from types import ModuleType
from typing import Annotated, Any, Self

import pytest
from pydantic import UUID1, AfterValidator, BaseModel, Field, create_model, model_validator
from pytest_mock import MockerFixture

from pipelex.cogt.content_generation import contract_fact_mocks, dry_mock, dry_run_factory, mock_draws, temporal_mocks
from pipelex.cogt.content_generation.assignment_models import LLMAssignment, ObjectAssignment
from pipelex.cogt.content_generation.cogt_run_params import CogtRunParams
from pipelex.cogt.content_generation.contract_fact_mocks import mock_number
from pipelex.cogt.content_generation.dry_mock import (
    build_mock_object,
    build_mock_objects,
    dry_llm_gen_object,
    dry_llm_gen_object_list,
    dry_search_gen_sourced_answer,
    dry_search_gen_structured_object,
)
from pipelex.cogt.content_generation.exceptions import DryRunMockBuildError
from pipelex.cogt.content_generation.mock_draws import MockValueKind, scoped_mock_draws
from pipelex.cogt.content_generation.temporal_mocks import mock_date, mock_datetime, mock_duration, mock_time
from pipelex.cogt.llm.llm_prompt import LLMPrompt
from pipelex.cogt.llm.llm_setting import LLMSetting
from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.memory import working_memory_factory
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.pipes.declared_item_count_scope import DryRunMockTally, scoped_dry_run_mock_budget
from pipelex.core.pipes.inputs.input_stuff_specs import TypedNamedStuffSpec
from pipelex.core.pipes.variable_multiplicity import VariableMultiplicity
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.pipe_operators.structure import pipe_structure
from pipelex.system.job_metadata import JobMetadata, RunMetadata
from pipelex.system.pipe_run_mode import PipeRunMode
from tests.helpers.mock_scopes import separate_mock_scopes

_SUBPROCESS_TIMEOUT_SECONDS = 300

# Builds one mock in a fresh process and prints it. Its texts are drawn from negated classes, written as a contract fact
# and as pydantic's own pattern, and its identifier is of the version Python makes from the clock.
_MOCK_SCRIPT = textwrap.dedent(
    r"""
    from datetime import datetime
    from typing import Annotated, Any

    from pydantic import UUID1, Field, create_model

    from pipelex.cogt.content_generation.dry_mock import build_mock_object
    from pipelex.core.concepts.contract_fact_projection import constrained_annotation
    from pipelex.core.stuffs.structured_content import StructuredContent
    from pipelex.runtime_boot import RuntimeBoot
    from pipelex.system.runtime import IntegrationMode

    RuntimeBoot.make(integration_mode=IntegrationMode.PYTEST, needs_inference=False)
    fields: dict[str, Any] = {
        "title": str,
        "count": int,
        "opened_at": datetime,
        "ticket_id": UUID1,
        "negated_class": constrained_annotation(annotation=str, facts={"pattern": r"^[^a-c]{12}$"}),
        "not_a_word": constrained_annotation(annotation=str, facts={"pattern": r"^\W{12}$"}),
        "native_negated_class": Annotated[str, Field(pattern=r"^[^d-f]{12}$")],
        "notes": dict[str, str],
    }
    model = create_model("ProcessMockModel", __base__=StructuredContent, **{name: (annotation, ...) for name, annotation in fields.items()})
    print("MOCK", build_mock_object(model).model_dump_json())
    """
)


class _Line(StructuredContent):
    label: str
    quantity: int
    is_taxed: bool


class _Invoice(StructuredContent):
    title: str
    reference: Annotated[str, Field(pattern=r"^[^a-z\s]{8}$")]
    lines: list[_Line]
    spare_line: _Line | None = None
    notes: dict[str, str]
    logo: ImageContent
    ticket_id: UUID1


class _Ticket(StructuredContent):
    reference: Annotated[str, Field(pattern=r"^T-[0-9]{2}$")]


class _Batch(StructuredContent):
    tickets: list[_Ticket]

    @model_validator(mode="after")
    def _references_are_unique(self) -> Self:
        if len({ticket.reference for ticket in self.tickets}) != len(self.tickets):
            msg = "Two tickets have the same reference"
            raise ValueError(msg)
        return self


class _Rating(StructuredContent):
    count: int
    other_count: int
    stars: Annotated[int, Field(ge=1, le=5)]
    score: Annotated[float, Field(ge=0, le=1)]
    rank: Annotated[int, Field(ge=1, le=10)]
    level: Annotated[int, Field(ge=0, le=6)]
    balance: Annotated[int, Field(ge=-3, le=3)]
    reference: Annotated[str, Field(pattern=r"^T-[0-9]{2}$")]


class _Discounted(StructuredContent):
    price: int
    discount: int

    @model_validator(mode="after")
    def _discount_is_at_most_the_price(self) -> Self:
        if self.discount > self.price:
            msg = "The discount is above the price"
            raise ValueError(msg)
        return self


class _Period(StructuredContent):
    end: date
    start: date
    offers: list[_Discounted]

    @model_validator(mode="after")
    def _start_comes_first(self) -> Self:
        if self.start > self.end:
            msg = "The start is after the end"
            raise ValueError(msg)
        return self


class _SalaryRange(StructuredContent):
    least: int
    greatest: int

    @model_validator(mode="after")
    def _greatest_is_above_the_least(self) -> Self:
        if self.greatest <= self.least:
            msg = "The greatest salary is not above the least"
            raise ValueError(msg)
        return self


class _Refusing(StructuredContent):
    count: int

    @model_validator(mode="after")
    def _refuse(self) -> Self:
        msg = "No value is accepted"
        raise ValueError(msg)


def _rating_at(*, dry_run_place: tuple[str, ...], pipe_code: str = "rate") -> dict[str, Any]:
    with scoped_mock_draws(slot="a rating", type_name="Rating", pipe_code=pipe_code, dry_run_place=dry_run_place):
        return build_mock_object(_Rating).model_dump()


_PLACES: tuple[tuple[str, ...], ...] = (
    (),
    *((f"step_{step}",) for step in range(1, 7)),
    *((f"step_{step}", f"{kind}_{number}") for step in range(1, 7) for kind in ("step", "branch", "item") for number in range(1, 5)),
    ("step_1", "branch_2", "item_3"),
)


def _ranked_values(*, facts: dict[str, Any]) -> dict[MockValueKind, set[Any]]:
    """Many values of each kind drawn in the open scope, enough for the kinds to start over."""
    draws: dict[MockValueKind, Callable[[], Any]] = {
        MockValueKind.NUMBER: lambda: mock_number(facts=facts),
        MockValueKind.DATE: mock_date,
        MockValueKind.DATETIME: mock_datetime,
        MockValueKind.TIME: mock_time,
        MockValueKind.DURATION: mock_duration,
    }
    return {kind: {draw() for _ in range(150)} for kind, draw in draws.items()}


def _ranked_values_of_the_inputs(*, facts: dict[str, Any]) -> dict[MockValueKind, set[Any]]:
    with scoped_mock_draws(slot="the inputs", type_name="Test", is_run_input=True):
        return _ranked_values(facts=facts)


def _mock_in_another_process(*, hash_seed: str) -> str:
    result = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
        [sys.executable, "-c", _MOCK_SCRIPT],
        env={**os.environ, "PYTHONHASHSEED": hash_seed},
        capture_output=True,
        text=True,
        check=False,
        timeout=_SUBPROCESS_TIMEOUT_SECONDS,
    )
    assert result.returncode == 0, result.stderr
    return next(line for line in result.stdout.splitlines() if line.startswith("MOCK "))


def _spec(*, name: str, multiplicity: VariableMultiplicity | None = None) -> TypedNamedStuffSpec:
    return TypedNamedStuffSpec(
        variable_name=name,
        concept=ConceptFactory.make(concept_code="Invoice", domain_code="mock_draws", description="Invoice", structure_class_name="Invoice"),
        structure_class=_Invoice,
        multiplicity=multiplicity,
    )


def _mock_dump(*, name: str, pipe_code: str | None) -> dict[str, Any]:
    return WorkingMemoryFactory.make_mock_stuff(_spec(name=name), pipe_code=pipe_code).content.model_dump(mode="json")


def _job_metadata(*, pipe_code: str, dry_run_place: tuple[str, ...] = ()) -> JobMetadata:
    return JobMetadata(
        run_metadata=RunMetadata(storage_scope="test/scope", read_scope=None, user_id="u", pipeline_run_id="run_mock_draws"),
        pipe_code=pipe_code,
        dry_run_place=dry_run_place,
    )


def _object_assignment(*, job_metadata: JobMetadata) -> ObjectAssignment:
    llm_assignment = LLMAssignment(
        job_metadata=job_metadata,
        cogt_run_params=CogtRunParams(run_mode=PipeRunMode.DRY),
        llm_setting=LLMSetting(model="gpt-4o", temperature=0.5),
        llm_prompt=LLMPrompt(),
    )
    return ObjectAssignment.make_for_class(object_class=_Invoice, llm_assignment=llm_assignment, nb_items=3)


def _object_leaf(job_metadata: JobMetadata) -> BaseModel:
    return dry_llm_gen_object(_object_assignment(job_metadata=job_metadata), object_class=_Invoice)


def _schema_object_leaf(job_metadata: JobMetadata) -> BaseModel:
    return dry_llm_gen_object(_object_assignment(job_metadata=job_metadata))


def _object_list_leaf(job_metadata: JobMetadata) -> list[BaseModel]:
    return dry_llm_gen_object_list(_object_assignment(job_metadata=job_metadata), object_class=_Invoice)


def _sourced_answer_leaf(job_metadata: JobMetadata) -> BaseModel:
    return dry_search_gen_sourced_answer(job_metadata=job_metadata)


def _structured_search_leaf(job_metadata: JobMetadata) -> BaseModel:
    return dry_search_gen_structured_object(output_class=_Invoice, job_metadata=job_metadata)


def _dump(value: BaseModel | list[BaseModel]) -> Any:
    return [item.model_dump(mode="json") for item in value] if isinstance(value, list) else value.model_dump(mode="json")


def _random_imports(*, module: ModuleType) -> list[str]:
    """The `random` imports a module runs, those made for its type annotations alone left out."""
    assert module.__file__ is not None
    tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
    typing_only = {
        id(node)
        for block in ast.walk(tree)
        if isinstance(block, ast.If) and isinstance(block.test, ast.Name) and block.test.id == "TYPE_CHECKING"
        for statement in block.body
        for node in ast.walk(statement)
    }
    found: list[str] = []
    for node in ast.walk(tree):
        if id(node) in typing_only:
            continue
        if isinstance(node, ast.Import):
            found.extend(f"line {node.lineno}: {alias.name}" for alias in node.names if alias.name in {"random", "secrets"})
        if isinstance(node, ast.ImportFrom) and node.module in {"random", "secrets"}:
            found.append(f"line {node.lineno}: {node.module}")
    return found


class TestMockDraws:
    @pytest.mark.parametrize("is_one_dry_run", [True, False])
    def test_mocks_built_on_several_threads_in_opposite_orders_are_the_same(self, is_one_dry_run: bool) -> None:
        """Branches of a dry run build their mocks at once, on the same factories and the same kept texts, in an order that varies."""
        shared_tally = DryRunMockTally() if is_one_dry_run else None
        places = [(f"slot_{index_place}", f"pipe_{index_place % 3}") for index_place in range(12)]
        nb_threads = 4
        barrier = threading.Barrier(nb_threads)

        def build_all(*, is_reversed: bool) -> dict[str, dict[str, Any]]:
            barrier.wait(timeout=30)
            with scoped_dry_run_mock_budget(tally=shared_tally):
                return {name: _mock_dump(name=name, pipe_code=pipe_code) for name, pipe_code in (reversed(places) if is_reversed else places)}

        with ThreadPoolExecutor(max_workers=nb_threads) as executor:
            futures = [executor.submit(build_all, is_reversed=bool(index_thread % 2)) for index_thread in range(nb_threads)]
            built = [future.result() for future in futures]
        assert all(mocks == built[0] for mocks in built[1:])
        assert len({mock["title"] for mock in built[0].values()}) == len(places)

    def test_a_mock_is_the_same_in_processes_hashing_texts_differently(self) -> None:
        """Python changes the order of a set of texts with each process, and a worker mocks in a process of its own."""
        assert _mock_in_another_process(hash_seed="1") == _mock_in_another_process(hash_seed="2")

    def test_the_items_of_a_list_differ(self) -> None:
        items = WorkingMemoryFactory.make_mock_stuff(_spec(name="invoices", multiplicity=3)).as_list_of_fixed_content_type(_Invoice).items
        assert len({item.title for item in items}) == 3
        assert len({item.lines[0].quantity for item in items}) == 3

    def test_a_list_requiring_unique_references_gets_them(self) -> None:
        """A text drawn from a `pattern` is seeded from its site, and the items of a list still each get another one."""
        with scoped_dry_run_mock_budget():
            batch = build_mock_object(_Batch, tickets=build_mock_objects(_Ticket, count=5))
        assert len({ticket.reference for ticket in batch.tickets}) == 5
        items = WorkingMemoryFactory.make_mock_stuff(_spec(name="invoices", multiplicity=3)).as_list_of_fixed_content_type(_Invoice).items
        assert len({item.reference for item in items}) == 3

    @pytest.mark.parametrize(
        ("name", "pipe_code"),
        [
            pytest.param("invoice", "other_pipe", id="another-pipe"),
            pytest.param("other_invoice", "a_pipe", id="another-slot"),
            pytest.param("invoice", None, id="an-input"),
        ],
    )
    def test_a_mock_is_the_same_at_its_place_and_another_elsewhere(self, name: str, pipe_code: str | None) -> None:
        mock = _mock_dump(name="invoice", pipe_code="a_pipe")
        assert mock == _mock_dump(name="invoice", pipe_code="a_pipe")
        assert mock["title"] != _mock_dump(name=name, pipe_code=pipe_code)["title"]

    @pytest.mark.parametrize(
        "leaf",
        [
            pytest.param(_object_leaf, id="object"),
            pytest.param(_schema_object_leaf, id="object-from-its-schema"),
            pytest.param(_object_list_leaf, id="list"),
            pytest.param(_sourced_answer_leaf, id="sourced-answer"),
            pytest.param(_structured_search_leaf, id="structured-search"),
        ],
    )
    def test_an_inference_leaf_draws_from_its_pipe(self, leaf: Callable[[JobMetadata], BaseModel | list[BaseModel]], mocker: MockerFixture) -> None:
        """Two pipes giving the same class get different mocks, and so do two runs of one pipe, each the same on every call."""
        mocker.patch("pipelex.cogt.content_generation.dry_mock.get_report_delegate")
        first = _dump(leaf(_job_metadata(pipe_code="a_pipe", dry_run_place=("step_1",))))
        assert first == _dump(leaf(_job_metadata(pipe_code="a_pipe", dry_run_place=("step_1",))))
        assert first != _dump(leaf(_job_metadata(pipe_code="other_pipe", dry_run_place=("step_1",))))
        assert first != _dump(leaf(_job_metadata(pipe_code="a_pipe", dry_run_place=("step_2",))))

    @pytest.mark.parametrize("parent", [(), ("step_2",), ("step_1", "outcome_a"), ("branch_3", "step_4")])
    @pytest.mark.parametrize("kind", ["step", "branch", "item"])
    def test_siblings_hold_different_values_whatever_their_pipes(self, kind: str, parent: tuple[str, ...]) -> None:
        """A template divides by the difference between two siblings' values: each number is one the others do not hold."""
        ratings = [_rating_at(dry_run_place=(*parent, f"{kind}_{number}"), pipe_code=f"pipe_{number}") for number in range(1, 6)]
        for name in _Rating.model_fields:
            values = {rating[name] for rating in ratings}
            assert len(values) == len(ratings), name

    def test_no_two_fields_of_two_siblings_share_an_unbounded_number(self) -> None:
        for number in range(1, 40):
            first, second = (_rating_at(dry_run_place=("step_2", f"item_{number + shift}")) for shift in (0, 1))
            assert {first["count"], first["other_count"]}.isdisjoint({second["count"], second["other_count"]})

    def test_the_items_of_two_batches_share_no_unbounded_number(self) -> None:
        counts = [_rating_at(dry_run_place=(f"step_{step}", f"item_{item}"))["count"] for step in (1, 2) for item in (1, 2)]
        assert len(set(counts)) == len(counts)

    @pytest.mark.parametrize(
        ("input_facts", "output_facts"),
        [
            ({}, {}),
            ({}, {"minimum": 10}),
            ({"minimum": 0}, {"minimum": 0, "maximum": 100}),
            ({"minimum": 10}, {}),
            ({"maximum": 1000}, {"minimum": 0}),
            ({"minimum": 0, "maximum": 100}, {"maximum": 1000}),
        ],
    )
    def test_an_output_holds_no_number_of_an_input(self, input_facts: dict[str, Any], output_facts: dict[str, Any]) -> None:
        """A template divides by the difference between an output's value and an input's, whatever wide bounds each has."""
        inputs = _ranked_values_of_the_inputs(facts=input_facts)
        assert len(inputs) == len(MockValueKind)
        for place in _PLACES:
            with scoped_mock_draws(slot="an output", type_name="Test", pipe_code="a_pipe", dry_run_place=place):
                outputs = _ranked_values(facts=output_facts)
            for kind, values in outputs.items():
                assert values.isdisjoint(inputs[kind]), (kind, place)

    @pytest.mark.parametrize("place", [("outcome_step_1",), ("outcome_1",), ("default",)])
    def test_an_outcome_stands_where_its_condition_does(self, place: tuple[str, ...]) -> None:
        after = _rating_at(dry_run_place=("step_2",))
        inside = _rating_at(dry_run_place=("step_1", *place))
        assert inside["stars"] != after["stars"]
        assert inside["count"] == _rating_at(dry_run_place=("step_1",))["count"]

    def test_a_class_wanting_its_values_the_other_way_gets_a_mock(self) -> None:
        for _ in separate_mock_scopes(count=50):
            offer = build_mock_object(_Discounted)
            assert offer.discount <= offer.price
        assert build_mock_object(_Period) == build_mock_object(_Period)

    def test_the_mocks_of_a_list_built_again_still_differ(self) -> None:
        offers = build_mock_objects(_Discounted, count=5)
        assert len({number for offer in offers for number in (offer.price, offer.discount)}) == 10

    def test_a_class_refusing_every_mock_is_refused_in_a_few_tries(self, mocker: MockerFixture) -> None:
        builds = mocker.spy(_Refusing, "__init__")
        with pytest.raises(DryRunMockBuildError):
            build_mock_object(_Refusing)
        assert 1 < builds.call_count <= 20

    @pytest.mark.parametrize("least_salary", [300, 1_000, 15_000])
    def test_a_class_wanting_larger_numbers_gets_them(self, least_salary: int) -> None:
        def accept(value: int) -> int:
            if value < least_salary:
                msg = "The salary is too low"
                raise ValueError(msg)
            return value

        salary = Annotated[int, AfterValidator(accept)]
        model = create_model(
            "Position", __base__=_SalaryRange, least=(salary, ...), greatest=(salary, ...), level=(Annotated[int, Field(le=200)], ...)
        )
        for _ in separate_mock_scopes(count=50):
            position = build_mock_object(model)
            assert least_salary <= position.least < position.greatest

    def test_a_list_built_with_no_tally_open_draws_each_text_once(self, mocker: MockerFixture) -> None:
        """A validation builds its mock inputs before any pipe run opens a tally."""
        draws = mocker.spy(contract_fact_mocks, "_pattern_draw")
        with scoped_dry_run_mock_budget():
            expected = build_mock_objects(_Ticket, count=60)
        nb_draws = draws.call_count
        draws.reset_mock()
        assert build_mock_objects(_Ticket, count=60) == expected
        assert draws.call_count == nb_draws

    def test_a_site_stops_drawing_with_no_tally_open(self, mocker: MockerFixture) -> None:
        """Once a site's draws took many steps, its mocks share the texts it has."""
        mocker.patch.object(contract_fact_mocks, "_SITE_DRAW_STEPS", 200)
        draws = mocker.spy(contract_fact_mocks, "_pattern_draw")
        with scoped_mock_draws(slot="a list of tickets", type_name="Ticket"):
            build_mock_objects(_Ticket, count=30)
            nb_draws = draws.call_count
            tickets = build_mock_objects(_Ticket, count=30)
        assert draws.call_count == nb_draws > 1
        assert len({ticket.reference for ticket in tickets}) < 30

    def test_an_input_keeps_its_texts_whatever_the_other_inputs_are(self) -> None:
        """Each input draws from its own seed, so adding an input to a pipe leaves the texts of the others as they were."""
        alone = WorkingMemoryFactory.make_mock_inputs([_spec(name="invoice")])
        with_another = WorkingMemoryFactory.make_mock_inputs([_spec(name="first_invoice"), _spec(name="invoice")])
        titles = {memory.get_stuff("invoice").content.model_dump()["title"] for memory in (alone, with_another)}
        assert len(titles) == 1

    def test_a_build_no_scope_names_is_seeded_from_its_class(self) -> None:
        assert build_mock_object(_Invoice) == build_mock_object(_Invoice)
        items = build_mock_objects(_Invoice, count=3)
        assert items == build_mock_objects(_Invoice, count=3)
        assert len({item.title for item in items}) == 3

    @pytest.mark.parametrize(
        "module",
        [contract_fact_mocks, dry_mock, dry_run_factory, temporal_mocks, working_memory_factory, pipe_structure],
        ids=lambda module: module.__name__,
    )
    def test_no_module_making_mocks_reads_the_random_module(self, module: ModuleType) -> None:
        """A mock value drawn from the `random` module changes with each call: a provider draws from `MOCK_RANDOM`."""
        assert _random_imports(module=module) == [], f"draw from `{mock_draws.__name__}.MOCK_RANDOM` instead"
