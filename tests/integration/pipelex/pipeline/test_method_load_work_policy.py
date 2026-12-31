"""What a method's load, resolution and validation state to the work policy, and what a refusal of it becomes."""

import json
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest
from mthds.protocol.pipe_io_contracts import PipeIOContract
from pytest_mock import MockerFixture

from pipelex.errors.bundle_validation_failure import BundleValidationFailure
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.interpreter_hub import (
    clear_current_library,
    get_current_library_id_or_none,
    get_library_manager,
    get_own_pipes,
    scoped_current_library,
)
from pipelex.pipeline.build_pipe_io_artifacts import build_pipe_io_artifacts
from pipelex.pipeline.direct_bundle_validator import DirectBundleValidator
from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.hint_warnings import build_hint_warnings
from pipelex.pipeline.input_form import qualify_current_library_crate
from pipelex.pipeline.pipe_io_contracts import build_pipe_io_contracts
from pipelex.pipeline.resolve_bundle import resolve_crate_from_method_dir
from pipelex.system.caller_identity import CallerIdentity
from pipelex.system.work_policy import WorkMeasure, WorkPlace, WorkRefusal, WorkRequest, work_policy_slot
from pipelex.tools.misc.json_size import json_size_of
from tests.helpers.recording_work_policy import REFUSAL, recording_work_policy

_CALLER = CallerIdentity(user_id="user-alice")

_REFINING_BUNDLE = """
domain = "letters"
main_pipe = "summarize"

[concept.Letter]
description = "A letter"
hints = { intent = "prose" }

[concept.Letter.structure]
sender = "Who wrote it"
body = "What it says"

[concept.Complaint]
description = "A complaint"
refines = "Letter"

[concept.UrgentComplaint]
description = "A complaint to answer today"
refines = "Complaint"

[pipe.summarize]
type = "PipeLLM"
description = "Summarize a complaint"
inputs = { complaint = "UrgentComplaint" }
output = "Letter"
prompt = "Summarize $complaint"

[pipe.answer]
type = "PipeLLM"
description = "Answer a complaint"
inputs = { complaint = "UrgentComplaint" }
output = "Letter"
prompt = "Answer $complaint"
"""

# The same bundle, its two pipes taking a code whose example and longest length are written in its schema beside its concept's.
_BUNDLE_WITH_SLOT_FACTS = _REFINING_BUNDLE.replace(
    'inputs = { complaint = "UrgentComplaint" }',
    'inputs = { complaint = "UrgentComplaint", code = { concept = "Text", max_length = 8, examples = ["ABC123"] } }',
).replace("$complaint", "$complaint under $code")


async def _validate(*, bundle: str | None = None, method_dir: Path | None = None) -> object:
    return await DirectBundleValidator().validate_bundles(
        mthds_contents=[bundle] if bundle is not None else None,
        mthds_sources=None,
        allow_signatures=True,
        library_dirs=None,
        caller_identity=_CALLER,
        graph_pipe_code=None,
        submitted_files=None,
        method_dir=method_dir,
        methods_dirs=None,
        read_scope=None,
        request_id=None,
        max_declared_item_count=None,
    )


def _assert_refused_by_the_policy(*, verdict: object) -> None:
    """The verdict is invalid, its one item stating the policy's reason and advice."""
    assert isinstance(verdict, BundleValidationFailure)
    assert verdict.problem.errors is not None
    assert len(verdict.problem.errors) == 1
    item_text = verdict.problem.errors[0].model_dump_json()
    assert PipelexErrorCode.DEPLOYMENT_WORK_REFUSED in item_text
    assert REFUSAL.reason in item_text
    assert REFUSAL.advice in item_text


def _schemas_of(*, contract: PipeIOContract) -> list[dict[str, Any]]:
    return [*(slot.json_schema for slot in contract.inputs.values()), contract.output.json_schema]


def _write_method(*, directory: Path, files: dict[str, str]) -> Path:
    for relative_path, text in files.items():
        path = directory / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return directory


@pytest.mark.asyncio(loop_scope="class")
class TestMethodLoadWorkPolicy:
    async def test_a_validation_states_its_work_for_its_caller(self) -> None:
        with recording_work_policy() as policy:
            await _validate(bundle=_REFINING_BUNDLE)

        assert all(request.caller_identity == _CALLER for request in policy.requests)
        # The letter: itself, two fields, one hint. Each concept refining it holds them again, with the concepts it refines.
        assert policy.amounts_at(place=WorkPlace.CONCEPT_CLASSES, measure=WorkMeasure.ITEMS) == [4 + 5 + 6]
        assert policy.amounts_at(place=WorkPlace.PIPE_FORMS, measure=WorkMeasure.ITEMS)
        assert policy.amounts_at(place=WorkPlace.PIPE_IO_CONTRACTS, measure=WorkMeasure.ITEMS)

    @pytest.mark.parametrize("place", [WorkPlace.CONCEPT_CLASSES, WorkPlace.PIPE_FORMS, WorkPlace.PIPE_IO_CONTRACTS])
    async def test_a_refusal_is_the_invalid_verdict_with_its_reason_and_advice(self, place: WorkPlace) -> None:
        with recording_work_policy(limits={place: 1}):
            verdict = await _validate(bundle=_REFINING_BUNDLE)

        _assert_refused_by_the_policy(verdict=verdict)

    async def test_the_patterns_of_a_method_are_added_up_and_a_refusal_is_the_invalid_verdict(self) -> None:
        """A field's pattern and an input's are one total, and the same pattern stated twice is counted once."""
        bundle = _REFINING_BUNDLE.replace(
            'sender = "Who wrote it"', 'sender = { type = "text", description = "Who wrote it", pattern = \'^[a-z]+$\' }'
        )
        bundle = bundle.replace(
            'inputs = { complaint = "UrgentComplaint" }',
            'inputs = { complaint = "UrgentComplaint", code = { concept = "Text", pattern = \'^(?:[A-Z]{2})+$\' } }',
        ).replace("$complaint", "$complaint under $code")
        with recording_work_policy() as policy:
            assert not isinstance(await _validate(bundle=bundle), BundleValidationFailure)
        nb_patterns = policy.amounts_at(place=WorkPlace.PATTERN_COMPILE, measure=WorkMeasure.ITEMS)
        characters = policy.amounts_at(place=WorkPlace.PATTERN_COMPILE, measure=WorkMeasure.CHARACTERS)
        assert nb_patterns[:2] == [1, 2]
        assert max(nb_patterns) == 2

        with recording_work_policy(limits={WorkPlace.PATTERN_COMPILE: max(characters)}):
            assert not isinstance(await _validate(bundle=bundle), BundleValidationFailure)
        with recording_work_policy(limits={WorkPlace.PATTERN_COMPILE: max(characters) - 1}):
            verdict = await _validate(bundle=bundle)
        _assert_refused_by_the_policy(verdict=verdict)

    async def test_missing_concepts_are_counted_with_every_concept_their_domain_declares(self) -> None:
        bundle = _REFINING_BUNDLE.replace('inputs = { complaint = "UrgentComplaint" }', 'inputs = { complaint = "UrgentComplain" }')
        with recording_work_policy() as policy:
            verdict = await _validate(bundle=bundle)
        assert isinstance(verdict, BundleValidationFailure)
        assert policy.amounts_at(place=WorkPlace.CLOSE_NAMES, measure=WorkMeasure.ITEMS) == [2 * 3]

        with recording_work_policy(limits={WorkPlace.CLOSE_NAMES: 5}):
            refused_verdict = await _validate(bundle=bundle)
        _assert_refused_by_the_policy(verdict=refused_verdict)

    async def test_a_method_tree_states_the_python_it_parses(self, tmp_path: Path) -> None:
        method_dir = _write_method(directory=tmp_path, files={"main.mthds": _REFINING_BUNDLE, "one.py": "ONE = 1\n", "two.py": "TWO = 'é'\n"})
        with recording_work_policy() as policy:
            await _validate(method_dir=method_dir)
        assert policy.amounts_at(place=WorkPlace.PYTHON_PARSE, measure=WorkMeasure.ITEMS) == [1, 2]
        assert policy.amounts_at(place=WorkPlace.PYTHON_PARSE, measure=WorkMeasure.BYTES) == [8, 19]
        assert policy.amounts_at(place=WorkPlace.PYTHON_PARSE, measure=WorkMeasure.ITEM_BYTES) == [8, 11]

        with recording_work_policy(limits={WorkPlace.PYTHON_PARSE: 10}):
            verdict = await _validate(method_dir=method_dir)
        _assert_refused_by_the_policy(verdict=verdict)

    async def test_a_refusal_while_a_step_is_built_keeps_its_reason_and_advice(self, tmp_path: Path, mocker: MockerFixture) -> None:
        """The module a `PipeFunc` step names is parsed as the step is built, whose refusals the load locates on the pipe."""
        mocker.patch("pipelex.pipe_operators.func.pipe_func.is_pipe_func_sandbox_hosted", return_value=True)
        # The check of the tree's Python parses the module first: left out, so the step's own question is the one refused.
        mocker.patch("pipelex.pipeline.validate_bundle._ensure_tree_python_parses")
        module = 'from pipelex.system.registries.func_registry import pipe_func\n\n\n@pipe_func()\ndef count_words(working_memory):\n    return "3"\n'
        step = """
[pipe.count]
type = "PipeFunc"
description = "Count the words"
output = "Text"
function_name = "counting.count_words"
"""
        method_dir = _write_method(directory=tmp_path, files={"main.mthds": _REFINING_BUNDLE + step, "counting.py": module})
        with recording_work_policy(limits={WorkPlace.PYTHON_PARSE: 1}) as policy:
            verdict = await _validate(method_dir=method_dir)
        _assert_refused_by_the_policy(verdict=verdict)
        assert len(policy.amounts_at(place=WorkPlace.PYTHON_PARSE, measure=WorkMeasure.ITEMS)) == 1

    async def test_a_main_pipe_that_names_nothing_leaves_the_verdict_valid_when_close_names_are_refused(self, tmp_path: Path) -> None:
        """A validation needs no entry pipe, so it needs no suggestion for the one its manifest misspells."""
        manifest = (
            '[package]\naddress = "github.com/acme/letters"\nversion = "0.1.0"\ndescription = "Letters"\nmain_pipe = "summarise"\n\n'
            '[exports.letters]\npipes = ["summarize", "summarise"]\n'
        )
        method_dir = _write_method(directory=tmp_path, files={"METHODS.toml": manifest, "main.mthds": _REFINING_BUNDLE})
        with recording_work_policy(limits={WorkPlace.CLOSE_NAMES: 0}) as policy:
            verdict = await _validate(method_dir=method_dir)
        assert WorkPlace.CLOSE_NAMES in {request.place for request in policy.requests}
        assert not isinstance(verdict, BundleValidationFailure)

    async def test_an_example_named_several_times_is_read_once(self, tmp_path: Path) -> None:
        example = json.dumps({"complaint": {"concept": "letters.UrgentComplaint", "content": {"sender": "Ada", "body": "Too loud"}}})
        manifest = """
[package]
name = "letters"
address = "github.com/acme/letters"
version = "1.0.0"
description = "Letters"
main_pipe = "summarize"
examples = ["examples/loud.json", "./examples/loud.json", "examples/loud.json"]

[exports.letters]
pipes = ["summarize"]
"""
        method_dir = _write_method(
            directory=tmp_path, files={"main.mthds": _REFINING_BUNDLE, "METHODS.toml": manifest, "examples/loud.json": example}
        )
        with recording_work_policy() as policy:
            verdict = await _validate(method_dir=method_dir)

        assert not isinstance(verdict, BundleValidationFailure)
        assert policy.amounts_at(place=WorkPlace.MANIFEST_EXAMPLES, measure=WorkMeasure.ITEMS) == [1]
        assert policy.amounts_at(place=WorkPlace.MANIFEST_EXAMPLES, measure=WorkMeasure.BYTES) == [len(example)]


class TestMethodResolutionWorkPolicy:
    @pytest.fixture(autouse=True)
    def release_the_resolved_library(self) -> Generator[None, None, None]:
        """A resolution leaves its library loaded and current on success, for its caller to release."""
        yield
        library_id = get_current_library_id_or_none()
        if library_id is not None:
            clear_current_library()
            get_library_manager().teardown(library_id=library_id)

    def test_the_crate_states_what_its_concepts_inherit(self, tmp_path: Path) -> None:
        method_dir = _write_method(directory=tmp_path, files={"main.mthds": _REFINING_BUNDLE})
        with recording_work_policy() as policy:
            crate = resolve_crate_from_method_dir(method_dir=method_dir)

        letter = crate.concepts["letters.Letter"]
        assert not isinstance(letter, str)
        assert isinstance(letter.structure, dict)
        fields = json_size_of(value={name: field.model_dump(mode="json", exclude_none=True) for name, field in letter.structure.items()})  # type: ignore[union-attr]  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType]
        hints = json_size_of(value=letter.hints)
        assert policy.amounts_at(place=WorkPlace.CRATE_NORMALIZATION, measure=WorkMeasure.CHARACTERS)[-1] == 2 * (
            fields.characters + hints.characters
        )
        assert policy.amounts_at(place=WorkPlace.CRATE_NORMALIZATION, measure=WorkMeasure.ITEMS)[-1] == 2 * (fields.values + hints.values)

        with (
            recording_work_policy(limits={WorkPlace.CRATE_NORMALIZATION: 1}),
            pytest.raises(ValidateBundleError) as exc_info,
        ):
            resolve_crate_from_method_dir(method_dir=method_dir)
        assert REFUSAL.reason in str(exc_info.value)

    def test_the_forms_and_the_contracts_state_the_size_they_are_written_at(self, tmp_path: Path) -> None:
        resolve_crate_from_method_dir(method_dir=_write_method(directory=tmp_path, files={"main.mthds": _BUNDLE_WITH_SLOT_FACTS}))
        with recording_work_policy() as policy:
            artifacts = build_pipe_io_artifacts(get_own_pipes())

        written = artifacts.model_dump(mode="json", exclude_none=True)
        schemas = [
            contract["json_schema"]
            for io_contract in written["pipe_io_contracts"].values()
            for contract in (*io_contract["inputs"].values(), io_contract["output"])
        ]
        schema_sizes = [json_size_of(value=schema) for schema in schemas]
        assert policy.amounts_at(place=WorkPlace.PIPE_IO_CONTRACTS, measure=WorkMeasure.CHARACTERS)[-1] == sum(
            size.characters for size in schema_sizes
        )
        assert policy.amounts_at(place=WorkPlace.PIPE_IO_CONTRACTS, measure=WorkMeasure.ITEMS)[-1] == sum(size.values for size in schema_sizes)

        # Each pipe adds its descriptor to the total of its side, a node two pipes share counted at both.
        form_characters = policy.amounts_at(place=WorkPlace.PIPE_FORMS, measure=WorkMeasure.CHARACTERS)
        assert len(form_characters) == 4
        assert form_characters[1] == 2 * form_characters[0]
        assert form_characters[3] == 2 * form_characters[2]

    def test_each_slot_with_facts_of_its_own_is_counted_at_its_own_size(self, tmp_path: Path) -> None:
        """Its schema is a copy made for it alone, so its size is never taken for that of another slot's."""
        pipes = "".join(
            f'[pipe.read_{index}]\ntype = "PipeLLM"\ndescription = "Read a code"\noutput = "Text"\nprompt = "Read $code"\n'
            f'inputs = {{ code = {{ concept = "Text", examples = ["{"x" * (index * 40 + 1)}"] }} }}\n\n'
            for index in range(40)
        )
        bundle = f'domain = "codes"\n\n{pipes}'
        resolve_crate_from_method_dir(method_dir=_write_method(directory=tmp_path, files={"main.mthds": bundle}))
        # Only the last total is kept: a policy keeping every request would keep the memory a size could be mistaken through.
        last_total = 0

        def keep_the_last_total(request: WorkRequest, /) -> WorkRefusal | None:
            nonlocal last_total
            last_total = request.amounts[WorkMeasure.CHARACTERS]
            return None

        with recording_work_policy():
            work_policy_slot.reset()
            work_policy_slot.install(policy=keep_the_last_total)
            contracts = build_pipe_io_contracts(get_own_pipes())
        written = sum(json_size_of(value=schema).characters for contract in contracts.values() for schema in _schemas_of(contract=contract))
        assert last_total == written

    def test_two_outputs_sharing_a_ref_keep_each_their_concept(self, tmp_path: Path) -> None:
        """Two packages may each declare a concept of the same domain and code: neither output takes the other's schema."""
        resolve_crate_from_method_dir(method_dir=_write_method(directory=tmp_path, files={"main.mthds": _REFINING_BUNDLE}))
        own_pipe = next(pipe for pipe in get_own_pipes() if pipe.code == "summarize")
        other_letter = own_pipe.output.concept.model_copy(update={"description": "A letter of the alphabet"})
        other_pipe = own_pipe.model_copy(update={"code": "spell", "output": own_pipe.output.model_copy(update={"concept": other_letter})})
        contracts = build_pipe_io_contracts([own_pipe, other_pipe])
        assert contracts["letters.summarize"].output.json_schema["description"] == "A letter"
        assert contracts["letters.spell"].output.json_schema["description"] == "A letter of the alphabet"

    def test_a_prevalidated_crate_asks_nothing(self, tmp_path: Path) -> None:
        """Its library was validated, and asked about, elsewhere: a worker may load it in workflow code."""
        crate = resolve_crate_from_method_dir(method_dir=_write_method(directory=tmp_path, files={"main.mthds": _REFINING_BUNDLE}))
        library_manager = get_library_manager()
        library_id, _ = library_manager.open_library()
        try:
            with scoped_current_library(library_id=library_id), recording_work_policy() as policy:
                assert library_manager.load_from_crate(library_id=library_id, crate=crate, is_crate_prevalidated=True)
        finally:
            library_manager.teardown(library_id=library_id)
        assert not policy.requests

    def test_nothing_is_asked_from_workflow_code(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        resolve_crate_from_method_dir(method_dir=_write_method(directory=tmp_path, files={"main.mthds": _REFINING_BUNDLE}))
        monkeypatch.setattr("pipelex.system.work_policy.get_workflow_execution", object)
        with recording_work_policy(limits={WorkPlace.PIPE_FORMS: 1, WorkPlace.PIPE_IO_CONTRACTS: 1}) as policy:
            build_pipe_io_artifacts(get_own_pipes())
        assert not policy.requests

    def test_hint_warnings_state_their_messages_and_the_names_locating_them(self, tmp_path: Path) -> None:
        bundle = _REFINING_BUNDLE.replace('intent = "prose"', 'mood = "calm"')
        resolve_crate_from_method_dir(method_dir=_write_method(directory=tmp_path, files={"main.mthds": bundle}))
        with recording_work_policy() as policy:
            warnings = build_hint_warnings(qualify_current_library_crate())

        assert len(warnings) == 1
        warning = warnings[0]
        locating_names = [warning.domain_code, warning.concept_code, warning.hint_key]
        assert policy.amounts_at(place=WorkPlace.HINT_WARNINGS, measure=WorkMeasure.ITEMS) == [1]
        assert policy.amounts_at(place=WorkPlace.HINT_WARNINGS, measure=WorkMeasure.CHARACTERS) == [
            len(warning.message) + sum(len(name) for name in locating_names if name)
        ]
