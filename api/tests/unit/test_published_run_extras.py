"""The published run request schemas carry every extension field the routes read, and `/execute` no start-only one.

`/execute` reads its extensions through `PipelineApiExtras` and `/start` through `PipelineApiStartExtras`, which adds
the fields only `/start` reads, while the OpenAPI artifact publishes them from two separate documentation models. A
field added to a route's extras and not to its documentation model is honored on the wire yet absent from the
contract, so no generated client can send it, and nothing else fails.
"""

from pipelex_api.schemas.models import PipelexApiExecuteRequest, PipelexApiStartRequest, PipelineApiExtras, PipelineApiStartExtras


class TestPublishedRunExtras:
    def test_start_request_publishes_every_extra(self) -> None:
        assert set(PipelineApiStartExtras.model_fields) <= set(PipelexApiStartRequest.model_fields)

    def test_execute_request_publishes_every_extra(self) -> None:
        """`/execute` reads every extension `/start` reads but the start-only ones, its caller-chosen run id and its caller webhooks included."""
        assert set(PipelineApiExtras.model_fields) <= set(PipelexApiExecuteRequest.model_fields)

    def test_execute_request_publishes_no_start_only_extra(self) -> None:
        """A field only `/start` reads is neither read nor published by `/execute`."""
        start_only = set(PipelineApiStartExtras.model_fields) - set(PipelineApiExtras.model_fields)
        assert start_only == {"validated_runtime_version"}
        assert not start_only & set(PipelexApiExecuteRequest.model_fields)
