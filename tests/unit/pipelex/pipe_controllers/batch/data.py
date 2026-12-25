from typing import ClassVar

from pipelex.pipe_controllers.batch.pipe_batch_blueprint import PipeBatchBlueprint


class PipeBatchInputTestCases:
    """Test cases for PipeBatch input validation."""

    # Valid test cases: (test_id, blueprint)
    VALID_SIMPLE_BATCH: ClassVar[tuple[str, PipeBatchBlueprint]] = (
        "valid_simple_batch",
        PipeBatchBlueprint(
            description="Test case: valid_simple_batch",
            inputs={"items": "native.Text"},
            output="native.Text",
            branch_pipe_code="process_item",
            input_list_name="items",
            input_item_name="item",
        ),
    )
