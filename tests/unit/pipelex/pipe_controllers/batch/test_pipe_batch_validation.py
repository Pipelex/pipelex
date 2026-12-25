import pytest
from pydantic import ValidationError

from pipelex.core.pipes.exceptions import PipeValidationError
from pipelex.pipe_controllers.batch.pipe_batch_blueprint import PipeBatchBlueprint
from pipelex.validation_error_types import PipeValidationErrorType


class TestPipeBatchValidation:
    @pytest.mark.parametrize(
        ("inputs", "input_item_name", "expected_message"),
        [
            pytest.param({"items": "Item[]"}, "items", "must not be the same as input list name", id="the-list-name"),
            pytest.param({"items": "Item[]", "context": "Text"}, "context", "must not be the same as any key in inputs", id="another-input"),
        ],
    )
    def test_rejects_an_input_item_name_that_is_an_input_name(self, inputs: dict[str, str], input_item_name: str, expected_message: str) -> None:
        """An item name taking the list's name, or shadowing another input, is refused with a typed PipeValidationError."""
        with pytest.raises(ValidationError) as exc_info:
            PipeBatchBlueprint(
                description="Process each item",
                inputs=inputs,
                output="Result[]",
                branch_pipe_code="process_item",
                input_list_name="items",
                input_item_name=input_item_name,
            )
        assert expected_message in str(exc_info.value)
        raw_errors = exc_info.value.errors()
        assert len(raw_errors) == 1
        original_error = raw_errors[0].get("ctx", {}).get("error")
        assert isinstance(original_error, PipeValidationError)
        assert original_error.error_type == PipeValidationErrorType.BATCH_ITEM_NAME_COLLISION

    @pytest.mark.parametrize(
        ("inputs", "input_item_name", "match"),
        [
            pytest.param({"other": "Text"}, "item", "Input list name", id="missing-list-name"),
            pytest.param({"items": "Item[]"}, "", "Empty input item name", id="empty-item-name"),
        ],
    )
    def test_rejects_a_list_name_not_in_inputs_or_an_empty_item_name(self, inputs: dict[str, str], input_item_name: str, match: str) -> None:
        with pytest.raises(ValidationError, match=match):
            PipeBatchBlueprint(
                description="Process each item",
                inputs=inputs,
                output="Result[]",
                branch_pipe_code="process_item",
                input_list_name="items",
                input_item_name=input_item_name,
            )

    @pytest.mark.parametrize(
        "input_item_name",
        [
            pytest.param("Item", id="pascal-case"),
            pytest.param("catalog.item", id="dotted"),
            pytest.param("_bound_item", id="the-reserved-prefix"),
            pytest.param("_item", id="underscore-led"),
            pytest.param("2nd_item", id="digit-led"),
        ],
    )
    def test_rejects_an_input_item_name_that_is_not_a_plain_input_name(self, input_item_name: str) -> None:
        """The batch stores each item under `input_item_name` for the branch pipe to read through an input, so it is a plain name."""
        with pytest.raises(ValidationError) as exc_info:
            PipeBatchBlueprint(
                description="Process each item",
                inputs={"items": "Item[]"},
                output="Result[]",
                branch_pipe_code="process_item",
                input_list_name="items",
                input_item_name=input_item_name,
            )
        refusals = [raw_error.get("ctx", {}).get("error") for raw_error in exc_info.value.errors()]
        assert len(refusals) == 1
        refusal = refusals[0]
        assert isinstance(refusal, PipeValidationError)
        assert refusal.error_type == PipeValidationErrorType.INVALID_INPUT_NAME
        assert refusal.variable_names == [input_item_name]
        assert f"The PipeBatch's `input_item_name`, '{input_item_name}', is not a plain input name" in str(refusal)

    @pytest.mark.parametrize(
        "input_item_name",
        [
            pytest.param("item", id="a-plain-name"),
            pytest.param("bound_item", id="the-prefix-without-its-underscore"),
            pytest.param("item2", id="a-digit-after-the-first-letter"),
        ],
    )
    def test_accepts_a_plain_input_item_name(self, input_item_name: str) -> None:
        blueprint = PipeBatchBlueprint(
            description="Process each item",
            inputs={"items": "Item[]"},
            output="Result[]",
            branch_pipe_code="process_item",
            input_list_name="items",
            input_item_name=input_item_name,
        )

        assert blueprint.input_item_name == input_item_name

    def test_rejects_an_input_list_name_taking_the_reserved_prefix(self) -> None:
        """The list's name is a plain input name, which no underscore-led name is."""
        with pytest.raises(ValidationError) as exc_info:
            PipeBatchBlueprint(
                description="Process each item",
                inputs={"items": "Item[]"},
                output="Result[]",
                branch_pipe_code="process_item",
                input_list_name="_bound_items",
                input_item_name="item",
            )
        refusals = [raw_error.get("ctx", {}).get("error") for raw_error in exc_info.value.errors()]
        list_name_refusals = [
            refusal for refusal in refusals if isinstance(refusal, PipeValidationError) and refusal.variable_names == ["_bound_items"]
        ]
        assert len(list_name_refusals) == 1
        assert list_name_refusals[0].error_type == PipeValidationErrorType.INVALID_INPUT_NAME
        assert "is not a valid input name" in str(list_name_refusals[0])
