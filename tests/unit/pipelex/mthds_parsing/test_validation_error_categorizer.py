import pytest
from pytest_mock import MockerFixture

from pipelex.mthds_parsing.exceptions import MthdsParserError
from pipelex.mthds_parsing.parser import MthdsParser
from pipelex.mthds_parsing.validation_error_categorizer import RawBundleConcepts
from pipelex.validation_error_types import PipeValidationErrorType

# A PipeBatch whose ``input_item_name`` equals its ``input_list_name`` — the collision
# ``PipeBatchBlueprint.validate_inputs`` raises as a ``PipeValidationError`` from inside a pydantic
# validator (pydantic wraps it as a ``value_error`` with the original in ``ctx["error"]``).
_PIPE_BATCH_COLLISION_MTHDS = """
domain = "batch_collision"
description = "PipeBatch input-name collision"

[concept]
Item = "an item"
Result = "a result"

[pipe.run_batch]
type = "PipeBatch"
description = "Batch over items"
inputs = { items = "Item[]" }
output = "Result[]"
branch_pipe_code = "process_item"
input_list_name = "items"
input_item_name = "items"
"""

# A PipeSequence step whose ``batch_over`` equals its ``batch_as`` — the collision
# ``SubPipeBlueprint.validate_batch_params`` raises (same wrapped-PipeValidationError shape, but
# nested deeper in the ``loc``: ``pipe.<code>.PipeSequence.steps.0``).
_SUB_PIPE_COLLISION_MTHDS = """
domain = "subpipe_collision"
description = "SubPipe batch_over/batch_as collision"

[concept]
Item = "an item"
Result = "a result"

[pipe.run_seq]
type = "PipeSequence"
description = "Sequence that batches a step over its own name"
inputs = { items = "Item[]" }
output = "Result"
steps = [
  { pipe = "process_one", batch_over = "items", batch_as = "items", result = "results" },
]
"""

# A misspelled field (`promtp`, pydantic's `extra_forbidden`, which no categorizer knows) in one pipe and
# an undeclared prompt variable in another.
_TYPO_BESIDE_UNDECLARED_VARIABLE_MTHDS = """
domain = "notes"
description = "Summarize and translate notes"

[pipe.summarize_notes]
type = "PipeLLM"
description = "Summarize the notes"
inputs = { notes = "Text" }
output = "Text"
promtp = "Summarize these notes"
prompt = "Summarize these notes: $notes"

[pipe.translate_notes]
type = "PipeLLM"
description = "Translate the notes"
inputs = { notes = "Text" }
output = "Text"
prompt = "Translate these notes into $language: $notes"
"""


class TestBlueprintValidationErrorCategorizer:
    @pytest.mark.parametrize(
        ("test_name", "mthds_content", "expected_pipe_code", "expected_domain_code", "expected_field_name"),
        [
            ("pipe_batch", _PIPE_BATCH_COLLISION_MTHDS, "run_batch", "batch_collision", "input_item_name"),
            ("sub_pipe_sequence_step", _SUB_PIPE_COLLISION_MTHDS, "run_seq", "subpipe_collision", "steps.0.batch_as"),
        ],
    )
    def test_wrapped_batch_collision_keeps_its_error_type(
        self,
        test_name: str,
        mthds_content: str,
        expected_pipe_code: str,
        expected_domain_code: str,
        expected_field_name: str,
    ) -> None:
        """A blueprint-stage ``PipeValidationError`` is categorized with its ``error_type``, not dropped.

        Before the fix the blueprint categorizer did not unwrap the pydantic ``value_error`` wrapping a
        ``PipeValidationError``, so the batch-name collision degraded to an uncategorized residual
        (``error_type`` absent). Both raise sites (``PipeBatchBlueprint`` and the nested
        ``SubPipeBlueprint`` step) must now survive as a categorized ``batch_item_name_collision`` item
        carrying the ``pipe_code`` / ``domain_code`` / ``source`` locators recovered from the parse.
        """
        source = f"{test_name}.mthds"
        with pytest.raises(MthdsParserError) as exc_info:
            MthdsParser.make_pipelex_bundle_blueprint(mthds_content=mthds_content, mthds_source=source)

        collision_items = [
            error for error in exc_info.value.validation_errors if error.error_type == PipeValidationErrorType.BATCH_ITEM_NAME_COLLISION
        ]
        assert len(collision_items) == 1, (
            f"Expected exactly one categorized batch_item_name_collision item, got error_types: "
            f"{[error.error_type for error in exc_info.value.validation_errors]}"
        )
        item = collision_items[0]
        assert item.pipe_code == expected_pipe_code
        assert item.domain_code == expected_domain_code
        assert item.source == source
        # The field it collides on, inside its pipe's table, with no shape tag pydantic routed a step through.
        assert item.field_name == expected_field_name
        assert item.message, "The categorized item must carry the explanatory message"
        # The recovered message is the PipeValidationError's own clean text, not pydantic's
        # "Value error, " prefixed wrapper.
        assert not item.message.startswith("Value error"), f"Expected the unwrapped clean message, got: {item.message!r}"

    def test_an_uncategorized_error_is_kept_beside_a_categorized_one(self) -> None:
        """An error no categorizer knows is an item of its own, located by its source, pipe and field path."""
        with pytest.raises(MthdsParserError) as exc_info:
            MthdsParser.make_pipelex_bundle_blueprint(mthds_content=_TYPO_BESIDE_UNDECLARED_VARIABLE_MTHDS, mthds_source="notes.mthds")

        errors = exc_info.value.validation_errors
        assert len(errors) == 2
        typo_error = next(error for error in errors if error.error_type is None)
        assert typo_error.pipe_code == "summarize_notes"
        assert typo_error.domain_code == "notes"
        assert typo_error.source == "notes.mthds"
        # The union tag pydantic routed through (`PipeLLM`) is not a field of the bundle.
        assert typo_error.field_path == "pipe.summarize_notes.promtp"
        assert typo_error.message == "Validation error at 'pipe.summarize_notes.promtp': Extra inputs are not permitted"
        assert any(error.error_type == PipeValidationErrorType.MISSING_INPUT_VARIABLE for error in errors)

    def test_a_misspelled_step_key_is_named_without_the_step_shape(self) -> None:
        """A sequence step validates through a union tagged by its shape, which is not a field of the bundle either."""
        mthds_content = _SUB_PIPE_COLLISION_MTHDS.replace('batch_as = "items", ', 'batch_as = "item", reslt = "x", ')
        with pytest.raises(MthdsParserError) as exc_info:
            MthdsParser.make_pipelex_bundle_blueprint(mthds_content=mthds_content, mthds_source="steps.mthds")

        typo_error = next(error for error in exc_info.value.validation_errors if error.error_type is None)
        assert typo_error.field_path == "pipe.run_seq.steps.0.reslt"

    @pytest.mark.parametrize("misspelled_key", ["prompt-template", "str"])
    def test_a_misspelled_key_is_named_whatever_it_looks_like(self, misspelled_key: str) -> None:
        """A key the author wrote stays in the field path even when it looks like one of pydantic's own elements."""
        mthds_content = _TYPO_BESIDE_UNDECLARED_VARIABLE_MTHDS.replace("promtp = ", f"{misspelled_key} = ")
        with pytest.raises(MthdsParserError) as exc_info:
            MthdsParser.make_pipelex_bundle_blueprint(mthds_content=mthds_content, mthds_source="notes.mthds")

        typo_error = next(error for error in exc_info.value.validation_errors if error.error_type is None)
        assert typo_error.field_path == f"pipe.summarize_notes.{misspelled_key}"
        assert typo_error.message == f"Validation error at 'pipe.summarize_notes.{misspelled_key}': Extra inputs are not permitted"

    def test_a_domain_that_is_not_a_string_locates_nothing(self) -> None:
        """The raw dict holds what the author wrote: a `domain = 123` is an error, never a locator."""
        with pytest.raises(MthdsParserError) as exc_info:
            MthdsParser.make_pipelex_bundle_blueprint(mthds_content='domain = 123\ndescription = "d"\n', mthds_source="numbers.mthds")

        (domain_error,) = exc_info.value.validation_errors
        assert domain_error.error_type is None
        assert domain_error.domain_code is None
        assert domain_error.source == "numbers.mthds"
        assert domain_error.field_path == "domain"

    def test_a_toml_syntax_error_carries_its_line_and_column(self) -> None:
        """Tomli counts both from 1, as the item's locators do."""
        with pytest.raises(MthdsParserError) as exc_info:
            MthdsParser.make_pipelex_bundle_blueprint(mthds_content='domain = "notes"\ndescription = "unterminated\n', mthds_source="notes.mthds")

        (syntax_error,) = exc_info.value.validation_errors
        assert (syntax_error.line, syntax_error.column) == (2, 28)
        assert syntax_error.source == "notes.mthds"
        assert "TOML syntax error" in syntax_error.message

    def test_redundant_inputs_are_each_judged_against_the_concepts_read_once(self, mocker: MockerFixture) -> None:
        """Every redundant dotted input says whether its root's concept holds its field, and a concept is read once for them all."""
        inputs_by_pipe = {
            "read_card": 'card = "Card", "card.title" = "Text"',
            "read_card_again": 'card = "Card", "card.title" = "Text"',
            "read_special_card": 'card = "SpecialCard", "card.title" = "Text"',
            "read_card_owner": 'card = "Card", "card.owner" = "Text"',
            "read_note": 'note = "Note", "note.title" = "Text"',
            "read_text": 'note = "Text", "note.text" = "Text"',
            "read_loop": 'loop = "LoopA", "loop.title" = "Text"',
            "read_unknown": 'thing = "Thing", "thing.title" = "Text"',
        }
        concepts = """[concept]
Card = { description = "A card", structure = { title = "Its title" } }
SpecialCard = { description = "A special card", refines = "Card" }
LoopA = { description = "A loop", refines = "LoopB" }
LoopB = { description = "A loop", refines = "LoopA" }
Note = "A note"
"""
        pipes = "".join(
            f'[pipe.{pipe_code}]\ndescription = "Read"\noutput = "Text"\ninputs = {{ {inputs} }}\n' for pipe_code, inputs in inputs_by_pipe.items()
        )
        read_spy = mocker.spy(RawBundleConcepts, "__getitem__")

        with pytest.raises(MthdsParserError) as exc_info:
            MthdsParser.make_pipelex_bundle_blueprint(mthds_content=f'domain = "cards"\n{concepts}{pipes}')

        reasons = {
            error.pipe_code: error.redundant_input_unwalkable_reason
            for error in exc_info.value.validation_errors
            if error.redundant_input_name is not None
        }
        assert reasons == {
            "read_card": None,
            "read_card_again": None,
            "read_special_card": None,
            "read_card_owner": "Cannot bind 'card.owner': 'card' holds a 'cards.Card', which has no field 'owner'. Its fields are: 'title'.",
            "read_note": (
                "Cannot bind 'note.title': 'note' holds a 'cards.Note', which is declared with neither a structure nor refines, "
                "so the segment 'title' has no structure to walk."
            ),
            "read_text": None,
            "read_loop": (
                "Cannot bind 'loop.title': 'loop' holds a 'cards.LoopA', which refines 'cards.LoopB', which refines 'cards.LoopA', "
                "which refines itself through a cycle, so the segment 'title' has no structure to walk."
            ),
            "read_unknown": (
                "Cannot bind 'thing.title': 'thing' holds a 'cards.Thing', which is not declared in this bundle, "
                "so the segment 'title' has no structure to walk."
            ),
        }
        assert [call.args[1] for call in read_spy.call_args_list].count("cards.Card") == 1

    def test_inputs_whose_concepts_refine_one_another_read_each_concept_once(self, mocker: MockerFixture) -> None:
        """Each refusal names what its root's concept refines, a long line of concepts by its first and its last."""
        concepts = "".join(f'[concept.Step{index}]\ndescription = "A step"\nrefines = "Step{index + 1}"\n' for index in range(20))
        concepts += '[concept.Step20]\ndescription = "The last step"\n'
        concepts += '[concept.LoopA]\ndescription = "A loop"\nrefines = "LoopB"\n[concept.LoopB]\ndescription = "A loop"\nrefines = "LoopA"\n'
        concepts += '[concept.ToLoop]\ndescription = "A way in"\nrefines = "LoopB"\n'
        roots = ["Step0", "Step0", "Step9", "Step10", "Step19", "Step20", "ToLoop", "LoopA", "LoopB"]
        pipes = "".join(
            f'[pipe.read_{index}]\ndescription = "Read"\noutput = "Text"\ninputs = {{ step = "{root}", "step.title" = "Text" }}\n'
            for index, root in enumerate(roots)
        )
        read_spy = mocker.spy(RawBundleConcepts, "__getitem__")

        with pytest.raises(MthdsParserError) as exc_info:
            MthdsParser.make_pipelex_bundle_blueprint(mthds_content=f'domain = "steps"\n{concepts}{pipes}')

        last_reason = "is declared with neither a structure nor refines"
        cycle_reason = "refines itself through a cycle"
        expected_reasons = [
            f"refines 'steps.Step1', which, 18 concepts further, refines 'steps.Step20', which {last_reason}",
            f"refines 'steps.Step1', which, 18 concepts further, refines 'steps.Step20', which {last_reason}",
            f"refines 'steps.Step10', which, 9 concepts further, refines 'steps.Step20', which {last_reason}",
            "".join(f"refines 'steps.Step{index}', which " for index in range(11, 21)) + last_reason,
            f"refines 'steps.Step20', which {last_reason}",
            last_reason,
            f"refines 'steps.LoopB', which refines 'steps.LoopA', which refines 'steps.LoopB', which {cycle_reason}",
            f"refines 'steps.LoopB', which refines 'steps.LoopA', which {cycle_reason}",
            f"refines 'steps.LoopA', which refines 'steps.LoopB', which {cycle_reason}",
        ]
        reasons = [error.redundant_input_unwalkable_reason for error in exc_info.value.validation_errors if error.redundant_input_name is not None]
        assert reasons == [
            f"Cannot bind 'step.title': 'step' holds a 'steps.{root}', which {expected_reason}, so the segment 'title' has no structure to walk."
            for root, expected_reason in zip(roots, expected_reasons, strict=True)
        ]
        read_refs = [call.args[1] for call in read_spy.call_args_list]
        assert len(read_refs) == len(set(read_refs))
