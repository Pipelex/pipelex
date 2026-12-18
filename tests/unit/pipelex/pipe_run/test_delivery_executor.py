import json
import logging
import socket
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from mthds.protocol.problem.registry import CoreCode
from pytest_mock import MockerFixture, MockType

from pipelex import log
from pipelex.cogt.exceptions import InferenceErrorCategory, LLMCompletionError
from pipelex.cogt.inference.error_classification import ProviderErrorMetadata
from pipelex.cogt.inference.provider_name import ProviderName
from pipelex.cogt.llm.llm_report import LLMTokensUsage
from pipelex.cogt.usage.cost_category import CostCategory
from pipelex.cogt.usage.token_category import TokenCategory
from pipelex.core.concepts.concept import Concept
from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.absence import AbsenceKind, AbsenceRecord
from pipelex.core.memory.exceptions import WorkingMemoryStuffNotFoundError
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.pipes.pipe_io_artifacts import (
    INPUT_FORM_FILE_NAME,
    OUTPUT_FORM_FILE_NAME,
    PIPE_IO_CONTRACTS_FILE_NAME,
    render_pipe_io_artifact_files,
)
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.number_content import NumberContent
from pipelex.core.stuffs.stuff import Stuff
from pipelex.core.stuffs.text_content import TextContent
from pipelex.errors.problem import PipelexProblem, ProblemView, caller_view_of
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.graph.graphspec import GraphSpec, NodeKind, NodeSpec, NodeStatus, PipelineRef
from pipelex.graph.method_source import MethodSource
from pipelex.interpreter_hub import get_concept_library, get_current_library_id_or_none, get_library_manager, scoped_current_library
from pipelex.pipe_run import caller_webhook_delivery as caller_webhook_delivery_module
from pipelex.pipe_run import delivery_executor as delivery_executor_module
from pipelex.pipe_run.delivery_assignment import (
    CallerWebhookTarget,
    DeliveryAssignment,
    DeliveryStatus,
    StorageTarget,
    WebhookTarget,
)
from pipelex.pipe_run.delivery_executor import DeliveryExecutor
from pipelex.pipe_run.exceptions import PipeJobError, StorageDeliveryError, WebhookDeliveryError
from pipelex.system.job_metadata import JobMetadata, RunMetadata
from pipelex.tools.network.exceptions import SsrfBlockedError
from tests.helpers.pipe_io_artifacts import make_pipe_io_artifacts
from tests.helpers.watched_reply import WatchedReplyBody, compressed_reply, twice_gzipped
from tests.unit.pipelex.errors.cases import ProblemViewsCases


def _records_with_message(*, caplog: pytest.LogCaptureFixture, message: str) -> list[logging.LogRecord]:
    """The delivery executor's records whose message is ``message``, in emission order."""
    return [record for record in caplog.records if record.name == delivery_executor_module.__name__ and record.getMessage() == message]


def _mock_webhook_client(mocker: MockerFixture) -> None:
    """Patch the delivery's HTTP client with one whose POST succeeds."""
    mock_client = mocker.AsyncMock()
    mock_response = mocker.MagicMock()
    mock_response.raise_for_status = mocker.Mock()
    mock_client.__aenter__ = mocker.AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = mocker.AsyncMock(return_value=False)
    mocker.patch.object(delivery_executor_module, "post_reading_status_only", new=mocker.AsyncMock(return_value=mock_response))
    mocker.patch("pipelex.pipe_run.delivery_executor.httpx.AsyncClient", return_value=mock_client)


def _make_failed_run_problem() -> PipelexProblem:
    """A failed run's problem in the operator's view: a provider rate limit, with the provider's own answer among its diagnostics."""
    error = LLMCompletionError(
        message="provider returned 429",
        error_category=InferenceErrorCategory.TRANSIENT,
        provider_metadata=ProviderErrorMetadata(
            provider=ProviderName.OPENAI,
            sdk_exception_type="RateLimitError",
            message="429 Too Many Requests",
            status_code=429,
            retry_after_seconds=2.5,
        ),
    ).with_error_code(CoreCode.PROVIDER_RATE_LIMITED)
    return error.to_problem(view=ProblemView.OPERATOR, pipeline_run_id="plr-failed")


def _make_main_stuff() -> Stuff:
    return Stuff(
        stuff_code="main-code",
        stuff_name="main_stuff",
        concept=Concept(
            code="Text",
            domain_code="native",
            description="Plain text",
            structure_class_name="TextContent",
        ),
        content=TextContent(text="Hello delivery!"),
    )


def _make_output_mock(mocker: MockerFixture) -> MockType:
    """A PipeOutput stand-in with the usage fields defaulted to None, like a run with usage assembly off."""
    mock_output: MockType = mocker.MagicMock()
    mock_output.tokens_usages = None
    mock_output.usage_assembly_error = None
    mock_output.pipe_io_artifacts = None
    mock_output.method_sources = None
    return mock_output


def _make_graph_spec() -> GraphSpec:
    return GraphSpec(
        graph_id="delivery_test_graph",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        pipeline_ref=PipelineRef(domain="test_domain", main_pipe="my_sequence"),
        nodes=[],
        edges=[],
    )


_COMPANION_FILE_NAMES = (PIPE_IO_CONTRACTS_FILE_NAME, INPUT_FORM_FILE_NAME, OUTPUT_FORM_FILE_NAME)


@pytest.mark.asyncio(loop_scope="class")
class TestDeliveryExecutor:
    async def test_execute_storage_only(self, mocker: MockerFixture) -> None:
        mock_storage = mocker.AsyncMock()
        mock_storage.store = mocker.AsyncMock(return_value="pipelex-storage://test-key")
        mock_storage.public_url = mocker.Mock(return_value="file:///tmp/results/plr-123")
        mocker.patch("pipelex.pipe_run.delivery_executor.get_storage_provider", return_value=mock_storage)

        mock_output = _make_output_mock(mocker)
        mock_output.working_memory_raw = None
        mock_output.working_memory.smart_dump.return_value = {"root": {}, "aliases": {}}
        mock_output.working_memory.resolve_main_stuff.return_value = _make_main_stuff()
        mock_output.graph_spec = None

        executor = DeliveryExecutor()
        assignment = DeliveryAssignment(storage=StorageTarget())

        await executor.execute(
            pipe_output=mock_output,
            storage_scope="tenant/plr-123",
            read_scope=None,
            pipeline_run_id="plr-123",
            delivery_assignment=assignment,
            status=DeliveryStatus.COMPLETED,
        )

        mock_storage.store.assert_called()
        stored_keys = [call.kwargs["key"] for call in mock_storage.store.call_args_list]
        assert any("tenant/plr-123/results/working_memory.json" in key for key in stored_keys)
        # A completed run always delivers a main stuff, so the main_stuff artifact files are always written.
        assert any("tenant/plr-123/results/main_stuff.json" in key for key in stored_keys)
        assert any("tenant/plr-123/results/main_stuff.md" in key for key in stored_keys)
        assert any("tenant/plr-123/results/main_stuff.html" in key for key in stored_keys)
        assert any("tenant/plr-123/results/tokens_usages.json" in key for key in stored_keys)

    async def test_each_stored_file_is_logged_at_debug_by_its_key(self, mocker: MockerFixture) -> None:
        """A user's log says which result files were written before a failure, one line per key."""
        from pipelex import log as pipelex_log  # ruff: ignore[import-outside-top-level]

        debug_spy = mocker.spy(pipelex_log, "debug")
        mock_storage = mocker.AsyncMock()
        mock_storage.store = mocker.AsyncMock(return_value="pipelex-storage://test-key")
        mocker.patch("pipelex.pipe_run.delivery_executor.get_storage_provider", return_value=mock_storage)

        mock_output = _make_output_mock(mocker)
        mock_output.working_memory_raw = None
        mock_output.working_memory.smart_dump.return_value = {"root": {}, "aliases": {}}
        mock_output.working_memory.resolve_main_stuff.return_value = _make_main_stuff()
        mock_output.graph_spec = None

        await DeliveryExecutor().execute(
            pipe_output=mock_output,
            storage_scope="tenant/plr-123",
            read_scope=None,
            pipeline_run_id="plr-123",
            delivery_assignment=DeliveryAssignment(storage=StorageTarget()),
            status=DeliveryStatus.COMPLETED,
        )

        stored_keys = [call.kwargs["key"] for call in mock_storage.store.call_args_list]
        logged_keys = [call.kwargs["fields"]["storage_key"] for call in debug_spy.call_args_list if call.args[0] == "Stored a delivery result file"]
        assert stored_keys
        assert logged_keys == stored_keys

    async def test_key_prefix_inserts_a_level_and_never_supplies_the_leaf(self, mocker: MockerFixture) -> None:
        """`results/` is the RUNTIME's leaf; `key_prefix` sits before it, never instead of it.

        A caller that passed `key_prefix="results"` — reading it as "the leaf" —
        got `<scope>/results/results/`, because this executor appends its own.
        That is a valid, stable, completely wrong location, and nothing fails:
        the write succeeds, the run reports COMPLETED, and only whoever later
        reads `<scope>/results/` finds an empty prefix. `pipelex-api` shipped
        exactly that, which is what this test pins down.
        """
        mock_storage = mocker.AsyncMock()
        mock_storage.store = mocker.AsyncMock(return_value="pipelex-storage://test-key")
        mock_storage.public_url = mocker.Mock(return_value="file:///tmp/results/plr-123")
        mocker.patch("pipelex.pipe_run.delivery_executor.get_storage_provider", return_value=mock_storage)

        mock_output = _make_output_mock(mocker)
        mock_output.working_memory_raw = None
        mock_output.working_memory.smart_dump.return_value = {"root": {}, "aliases": {}}
        mock_output.working_memory.resolve_main_stuff.return_value = _make_main_stuff()
        mock_output.graph_spec = None

        await DeliveryExecutor().execute(
            pipe_output=mock_output,
            storage_scope="tenant/plr-123",
            read_scope=None,
            pipeline_run_id="plr-123",
            delivery_assignment=DeliveryAssignment(storage=StorageTarget(key_prefix="attempt-2")),
            status=DeliveryStatus.COMPLETED,
        )

        stored_keys = [call.kwargs["key"] for call in mock_storage.store.call_args_list]
        assert stored_keys
        for key in stored_keys:
            # The prefix is an EXTRA level between the scope and the leaf, and the
            # leaf appears exactly once however the caller spells the prefix.
            assert key.startswith("tenant/plr-123/attempt-2/results/")
            assert key.count("/results/") == 1

    async def test_execute_webhook_only(self, mocker: MockerFixture) -> None:
        mock_client = mocker.AsyncMock()
        mock_response = mocker.MagicMock()
        mock_response.raise_for_status = mocker.Mock()
        mock_client.__aenter__ = mocker.AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = mocker.AsyncMock(return_value=False)
        post_mock = mocker.patch.object(delivery_executor_module, "post_reading_status_only", new=mocker.AsyncMock(return_value=mock_response))
        mocker.patch("pipelex.pipe_run.delivery_executor.httpx.AsyncClient", return_value=mock_client)

        executor = DeliveryExecutor()
        assignment = DeliveryAssignment(
            webhooks=[WebhookTarget(url="https://example.com/callback")],
        )

        await executor.execute(
            pipe_output=None,
            storage_scope="test-user",
            read_scope=None,
            pipeline_run_id="plr-456",
            delivery_assignment=assignment,
            status=DeliveryStatus.COMPLETED,
        )

        post_mock.assert_called_once()
        call_kwargs = post_mock.call_args
        payload = call_kwargs.kwargs["json_body"]
        assert payload["pipeline_run_id"] == "plr-456"
        assert payload["state"] == "COMPLETED"
        # Transitional legacy spelling rides along for one release (master D1/D7).
        assert payload["status"] == "COMPLETED"
        assert "result_url" not in payload

    async def test_execute_webhook_with_custom_payload(self, mocker: MockerFixture) -> None:
        mock_client = mocker.AsyncMock()
        mock_response = mocker.MagicMock()
        mock_response.raise_for_status = mocker.Mock()
        mock_client.__aenter__ = mocker.AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = mocker.AsyncMock(return_value=False)
        post_mock = mocker.patch.object(delivery_executor_module, "post_reading_status_only", new=mocker.AsyncMock(return_value=mock_response))
        mocker.patch("pipelex.pipe_run.delivery_executor.httpx.AsyncClient", return_value=mock_client)

        executor = DeliveryExecutor()
        assignment = DeliveryAssignment(
            webhooks=[WebhookTarget(url="https://example.com", payload={"custom": "data"})],
        )

        await executor.execute(
            pipe_output=None,
            storage_scope="test-user",
            read_scope=None,
            pipeline_run_id="plr-789",
            delivery_assignment=assignment,
            status=DeliveryStatus.FAILED,
        )

        payload = post_mock.call_args.kwargs["json_body"]
        assert payload["status"] == "FAILED"
        assert payload["custom"] == "data"

    async def test_execute_no_storage_on_failure(self, mocker: MockerFixture) -> None:
        """Storage should be skipped when pipe_output is None (failure case)."""
        mock_storage = mocker.AsyncMock()
        mocker.patch("pipelex.pipe_run.delivery_executor.get_storage_provider", return_value=mock_storage)

        executor = DeliveryExecutor()
        assignment = DeliveryAssignment(storage=StorageTarget())

        await executor.execute(
            pipe_output=None,
            storage_scope="test-user",
            read_scope=None,
            pipeline_run_id="plr-fail",
            delivery_assignment=assignment,
            status=DeliveryStatus.FAILED,
        )

        mock_storage.store.assert_not_called()

    async def test_storage_failure_raises(self, mocker: MockerFixture) -> None:
        """An uncoded failure of the storage is the storage being unavailable, naming the storage's kind."""
        mock_storage = mocker.AsyncMock()
        mock_storage.storage_kind = "s3"
        mock_storage.store = mocker.AsyncMock(side_effect=Exception("S3 down"))
        mocker.patch("pipelex.pipe_run.delivery_executor.get_storage_provider", return_value=mock_storage)

        mock_output = _make_output_mock(mocker)
        mock_output.working_memory_raw = None
        mock_output.working_memory.smart_dump.return_value = {}
        mock_output.working_memory.resolve_main_stuff.return_value = _make_main_stuff()
        mock_output.graph_spec = None

        executor = DeliveryExecutor()
        assignment = DeliveryAssignment(storage=StorageTarget())

        with pytest.raises(StorageDeliveryError) as raised:
            await executor.execute(
                pipe_output=mock_output,
                storage_scope="test-user",
                read_scope=None,
                pipeline_run_id="plr-err",
                delivery_assignment=assignment,
                status=DeliveryStatus.COMPLETED,
            )

        caller = raised.value.to_problem(view=ProblemView.CALLER)
        assert caller.code == PipelexErrorCode.STORAGE_UNAVAILABLE
        assert caller.params is not None
        assert caller.params.as_wire() == {"scheme": "s3"}

    async def test_generate_result_files_raises_without_main_stuff_typed(self, mocker: MockerFixture) -> None:
        """A completed run always resolves its declared output — a typed working memory with neither
        a main stuff nor a recorded absence is a contract violation, not an empty envelope.
        """
        mock_output = _make_output_mock(mocker)
        mock_output.working_memory_raw = None
        mock_output.working_memory = WorkingMemory()
        mock_output.graph_spec = None

        with pytest.raises(WorkingMemoryStuffNotFoundError):
            await DeliveryExecutor().generate_result_files(mock_output, read_scope=None)

    async def test_generate_result_files_raises_without_main_stuff_raw(self, mocker: MockerFixture) -> None:
        """Same contract on the raw (cross-process) path: neither a raw main stuff nor a recorded absence fails loudly."""
        mock_output = _make_output_mock(mocker)
        mock_output.working_memory_raw = {"root": {}, "aliases": {}}
        mock_output.graph_spec = None

        with pytest.raises(PipeJobError):
            await DeliveryExecutor().generate_result_files(mock_output, read_scope=None)

    async def test_generate_result_files_absent_main_typed(self, mocker: MockerFixture) -> None:
        """An absent main output is a first-class success: the typed arm delivers an explicit
        absence artifact (main_stuff.json/md/html) instead of raising.
        """
        working_memory = WorkingMemory()
        working_memory.record_new_main_absence(
            AbsenceRecord(
                variable_name="penalty_summary",
                kind=AbsenceKind.DECLARED_ABSENT,
                reason="no penalty clause found in this contract",
                producing_pipe="check_penalty_clause",
            ),
        )
        mock_output = _make_output_mock(mocker)
        mock_output.working_memory_raw = None
        mock_output.working_memory = working_memory
        mock_output.graph_spec = None

        files = await DeliveryExecutor().generate_result_files(mock_output, read_scope=None)

        assert "working_memory.json" in files
        json_text = files["main_stuff.json"].data.decode("utf-8")
        assert '"absent": true' in json_text
        assert "no penalty clause found in this contract" in json_text
        assert "check_penalty_clause" in json_text
        md_text = files["main_stuff.md"].data.decode("utf-8")
        assert "absent" in md_text.lower()
        assert "no penalty clause found in this contract" in md_text
        assert "main_stuff.html" in files

    async def test_generate_result_files_absent_main_raw(self, mocker: MockerFixture) -> None:
        """Same on the raw (cross-process) path: a recorded main absence in the raw ledger delivers
        the absence artifact instead of the contract-violation error.
        """
        mock_output = _make_output_mock(mocker)
        mock_output.working_memory_raw = {
            "root": {},
            "aliases": {},
            "absences": {
                "main_stuff": {
                    "variable_name": "penalty_summary",
                    "kind": "skipped",
                    "reason": "skipped because input 'penalty_clause' is absent",
                    "producing_pipe": "summarize_penalty",
                    "upstream": None,
                },
            },
        }
        mock_output.graph_spec = None

        files = await DeliveryExecutor().generate_result_files(mock_output, read_scope=None)

        json_text = files["main_stuff.json"].data.decode("utf-8")
        assert '"absent": true' in json_text
        assert "skipped because input 'penalty_clause' is absent" in json_text
        md_text = files["main_stuff.md"].data.decode("utf-8")
        assert "summarize_penalty" in md_text
        assert "main_stuff.html" in files

    async def test_generate_result_files_writes_usage_artifact_with_records(self, mocker: MockerFixture) -> None:
        """The tokens_usages.json artifact carries the run's usage in the client wire shape
        (``TokensUsageRecord``): computed ``cost``, no ``unit_costs``, no ``job_metadata`` —
        so a durable client reads costs from the polled result files alone.
        """
        mock_output = _make_output_mock(mocker)
        mock_output.working_memory_raw = None
        mock_output.working_memory.smart_dump.return_value = {"root": {}, "aliases": {}}
        mock_output.working_memory.resolve_main_stuff.return_value = _make_main_stuff()
        mock_output.graph_spec = None
        mock_output.tokens_usages = [
            LLMTokensUsage(
                model_type="llm",
                job_metadata=JobMetadata(
                    run_metadata=RunMetadata(storage_scope="test/scope", read_scope=None, user_id="test-user", pipeline_run_id="plr-usage")
                ),
                inference_model_name="test-model",
                inference_model_id="test-model-id",
                nb_tokens_by_category={TokenCategory.INPUT: 15, TokenCategory.OUTPUT: 4},
                unit_costs={CostCategory.INPUT: 3.0, CostCategory.OUTPUT: 15.0},
            )
        ]

        files = await DeliveryExecutor().generate_result_files(mock_output, read_scope=None)

        assert files["tokens_usages.json"].content_type == "application/json"
        usage_doc = json.loads(files["tokens_usages.json"].data.decode("utf-8"))
        assert usage_doc["usage_assembly_error"] is None
        records = usage_doc["tokens_usages"]
        assert len(records) == 1
        record = records[0]
        assert record["model_type"] == "llm"
        assert record["inference_model_name"] == "test-model"
        assert record["inference_model_id"] == "test-model-id"
        assert record["nb_tokens_by_category"] == {"input": 15, "output": 4}
        assert record["cost"] == 15 * (3.0 / 1_000_000) + 4 * (15.0 / 1_000_000)
        assert "unit_costs" not in record
        assert "job_metadata" not in record

    async def test_generate_result_files_usage_artifact_null_when_usage_off(self, mocker: MockerFixture) -> None:
        """A run with usage assembly off still writes the artifact with explicit nulls, so a
        durable client can tell "usage off for this run" (file present, null) from "run
        delivered before the artifact existed" (file absent).
        """
        mock_output = _make_output_mock(mocker)
        mock_output.working_memory_raw = None
        mock_output.working_memory.smart_dump.return_value = {"root": {}, "aliases": {}}
        mock_output.working_memory.resolve_main_stuff.return_value = _make_main_stuff()
        mock_output.graph_spec = None

        files = await DeliveryExecutor().generate_result_files(mock_output, read_scope=None)

        usage_doc = json.loads(files["tokens_usages.json"].data.decode("utf-8"))
        assert usage_doc == {"tokens_usages": None, "usage_assembly_error": None}

    async def test_generate_result_files_usage_artifact_carries_assembly_error(self, mocker: MockerFixture) -> None:
        """A failed usage assembly surfaces on the artifact instead of silently reading as "usage off"."""
        mock_output = _make_output_mock(mocker)
        mock_output.working_memory_raw = None
        mock_output.working_memory.smart_dump.return_value = {"root": {}, "aliases": {}}
        mock_output.working_memory.resolve_main_stuff.return_value = _make_main_stuff()
        mock_output.graph_spec = None
        mock_output.usage_assembly_error = "usage event read failed"

        files = await DeliveryExecutor().generate_result_files(mock_output, read_scope=None)

        usage_doc = json.loads(files["tokens_usages.json"].data.decode("utf-8"))
        assert usage_doc == {"tokens_usages": None, "usage_assembly_error": "usage event read failed"}

    async def test_generate_result_files_writes_the_graphspec_companions_typed(self, mocker: MockerFixture) -> None:
        """A run that carried its I/O artifacts delivers them beside graphspec.json, byte for byte as the
        run's own renderer wrote them, so a hosted results prefix reads like a local results directory.
        """
        mock_output = _make_output_mock(mocker)
        mock_output.working_memory_raw = None
        mock_output.working_memory.smart_dump.return_value = {"root": {}, "aliases": {}}
        mock_output.working_memory.resolve_main_stuff.return_value = _make_main_stuff()
        mock_output.graph_spec = _make_graph_spec()
        artifacts = make_pipe_io_artifacts()
        mock_output.pipe_io_artifacts = artifacts

        files = await DeliveryExecutor().generate_result_files(mock_output, read_scope=None)

        assert "graphspec.json" in files
        expected = render_pipe_io_artifact_files(artifacts)
        for file_name in _COMPANION_FILE_NAMES:
            assert files[file_name].content_type == "application/json"
            assert files[file_name].data.decode("utf-8") == expected[file_name]

    async def test_generate_result_files_writes_the_graphspec_companions_raw(self, mocker: MockerFixture) -> None:
        """The raw working-memory branch (a worker without the bundle's classes) delivers them too: the
        artifacts are already built, so no class registry is needed to write them.
        """
        mock_output = _make_output_mock(mocker)
        mock_output.working_memory_raw = {"root": {"main_stuff": {"content": {"text": "hi"}}}, "aliases": {}}
        mock_output.graph_spec = _make_graph_spec()
        mock_output.pipe_io_artifacts = make_pipe_io_artifacts()

        files = await DeliveryExecutor().generate_result_files(mock_output, read_scope=None)

        assert "graphspec.json" in files
        for file_name in _COMPANION_FILE_NAMES:
            assert file_name in files

    async def test_generate_result_files_embeds_the_artifacts_in_the_page(self, mocker: MockerFixture) -> None:
        """The delivered page shows the recorded values from the artifacts the output carries, a worker's included."""
        mock_output = _make_output_mock(mocker)
        mock_output.working_memory_raw = {"root": {"main_stuff": {"content": {"text": "hi"}}}, "aliases": {}}
        graph_spec = _make_graph_spec()
        node = NodeSpec(node_id="n1", kind=NodeKind.OPERATOR, domain_code="probe", pipe_code="summarize", status=NodeStatus.SUCCEEDED)
        mock_output.graph_spec = graph_spec.model_copy(update={"nodes": [node]})
        mock_output.pipe_io_artifacts = make_pipe_io_artifacts(pipe_ref="probe.summarize")

        files = await DeliveryExecutor().generate_result_files(mock_output, read_scope=None)

        assert b'id="mthds-pipe-io-artifacts"' in files["reactflow.html"].data

    @pytest.mark.parametrize("has_sources", [True, False])
    async def test_generate_result_files_embeds_the_methods_files_in_the_page(self, mocker: MockerFixture, has_sources: bool) -> None:
        """The delivered page holds the files the run carried, and no such element when it carried none."""
        mock_output = _make_output_mock(mocker)
        mock_output.working_memory_raw = {"root": {"main_stuff": {"content": {"text": "hi"}}}, "aliases": {}}
        mock_output.graph_spec = _make_graph_spec()
        if has_sources:
            mock_output.method_sources = [MethodSource(name="main.mthds", content="THE METHOD TEXT")]

        files = await DeliveryExecutor().generate_result_files(mock_output, read_scope=None)

        page = files["reactflow.html"].data.decode("utf-8")
        assert ('id="mthds-sources"' in page) is has_sources
        assert ("THE METHOD TEXT" in page) is has_sources
        assert "THE METHOD TEXT" not in files["graphspec.json"].data.decode("utf-8")

    async def test_generate_result_files_omits_the_companions_without_artifacts(self, mocker: MockerFixture) -> None:
        mock_output = _make_output_mock(mocker)
        mock_output.working_memory_raw = None
        mock_output.working_memory.smart_dump.return_value = {"root": {}, "aliases": {}}
        mock_output.working_memory.resolve_main_stuff.return_value = _make_main_stuff()
        mock_output.graph_spec = _make_graph_spec()

        files = await DeliveryExecutor().generate_result_files(mock_output, read_scope=None)

        assert "graphspec.json" in files
        for file_name in _COMPANION_FILE_NAMES:
            assert file_name not in files

    async def test_generate_result_files_omits_the_companions_without_a_graph(self, mocker: MockerFixture) -> None:
        """The companions describe a graphspec: no graphspec, no companions, whatever the output carries."""
        mock_output = _make_output_mock(mocker)
        mock_output.working_memory_raw = None
        mock_output.working_memory.smart_dump.return_value = {"root": {}, "aliases": {}}
        mock_output.working_memory.resolve_main_stuff.return_value = _make_main_stuff()
        mock_output.graph_spec = None
        mock_output.pipe_io_artifacts = make_pipe_io_artifacts()

        files = await DeliveryExecutor().generate_result_files(mock_output, read_scope=None)

        assert "graphspec.json" not in files
        for file_name in _COMPANION_FILE_NAMES:
            assert file_name not in files

    async def test_try_local_hydrate_stuff_returns_typed_for_builtin(self) -> None:
        from pipelex.core.stuffs.text_content import TextContent  # ruff: ignore[import-outside-top-level]
        from pipelex.runtime_hub import get_class_registry  # ruff: ignore[import-outside-top-level]

        registry = get_class_registry()
        if not registry.has_class(name="TextContent"):
            registry.register_class(TextContent)

        stuff_raw = {
            "stuff_code": "test",
            "stuff_name": "greeting",
            "concept": "native.Text",
            "content": {"text": "Hello!"},
        }

        result = DeliveryExecutor.try_local_hydrate_stuff(stuff_raw)

        assert result is not None
        assert isinstance(result.content, TextContent)
        assert result.content.text == "Hello!"

    @pytest.mark.parametrize("anything_is_a_list", [False, True])
    async def test_try_local_hydrate_stuff_reads_an_anything_content_by_its_own_markers(self, anything_is_a_list: bool) -> None:
        """`native.Anything` names no class to look up, so the delivery hydrates it from the content's own
        markers rather than falling back to a raw render that would show them.
        """
        working_memory = WorkingMemory()
        content = ListContent(items=[TextContent(text="a"), NumberContent(number=1)]) if anything_is_a_list else TextContent(text="Hello!")
        working_memory.root["main_stuff"] = Stuff(
            stuff_code="test",
            stuff_name="main_stuff",
            concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.ANYTHING),
            content=content,
        )
        stuff_raw = json.loads(json.dumps(working_memory.dump_for_transport()))["root"]["main_stuff"]

        result = DeliveryExecutor.try_local_hydrate_stuff(stuff_raw)

        assert result is not None
        assert result.concept.concept_ref == "native.Anything"
        assert result.content == content

    async def test_try_local_hydrate_stuff_returns_none_for_unknown_concept(self, mocker: MockerFixture) -> None:
        """A dynamic concept is unknown to a crate-free delivery worker: the ref resolves to nothing, the raw render takes over.

        That is the expected path for most hosted results, so it is a debug line naming the concept, never a warning.
        """
        from pipelex import log as pipelex_log  # ruff: ignore[import-outside-top-level]

        warn_spy = mocker.spy(pipelex_log, "warning")
        debug_spy = mocker.spy(pipelex_log, "debug")

        stuff_raw = {
            "stuff_code": "test",
            "stuff_name": "x",
            "concept": "dynamic_test.Greeting",
            "content": {"message": "hi"},
        }

        result = DeliveryExecutor.try_local_hydrate_stuff(stuff_raw)

        assert result is None
        assert warn_spy.call_count == 0
        unknown_concept_calls = [
            call for call in debug_spy.call_args_list if call.args[0] == "A delivered result's concept is not known here and was rendered raw"
        ]
        assert len(unknown_concept_calls) == 1
        assert unknown_concept_calls[0].kwargs["fields"] == {"concept_ref": "dynamic_test.Greeting"}

    async def test_a_hydration_failure_is_logged_without_the_values_it_refused(self, mocker: MockerFixture) -> None:
        """A content that does not validate falls back to the raw render, and the warning says where and why it failed
        without quoting the run's own result, which a pydantic error's text would.
        """
        from pipelex import log as pipelex_log  # ruff: ignore[import-outside-top-level]

        warn_spy = mocker.spy(pipelex_log, "warning")
        stuff_raw = {"stuff_code": "test", "stuff_name": "greeting", "concept": "native.Text", "content": {"text": ["secret-result-value"]}}

        result = DeliveryExecutor.try_local_hydrate_stuff(stuff_raw)

        assert result is None
        (warning_call,) = warn_spy.call_args_list
        assert warning_call.args[0] == "A delivered result could not be hydrated and was rendered raw"
        assert warning_call.kwargs["fields"]["error.type"] == "ValidationError"
        assert warning_call.kwargs["fields"]["error.message"].startswith("text: ")
        assert "secret-result-value" not in str(warning_call)

    async def test_try_local_hydrate_stuff_returns_none_for_malformed_dict(self, mocker: MockerFixture) -> None:
        from pipelex import log as pipelex_log  # ruff: ignore[import-outside-top-level]

        warn_spy = mocker.spy(pipelex_log, "warning")

        stuff_raw: dict[str, object] = {"stuff_code": "test", "content": {"text": "x"}}

        result = DeliveryExecutor.try_local_hydrate_stuff(stuff_raw)

        assert result is None
        assert warn_spy.call_count == 1

    async def test_try_local_hydrate_stuff_returns_none_for_object_form_concept(self, mocker: MockerFixture) -> None:
        """The full-object concept a stale runtime dumped is not a shape the reader accepts: raw render, with a warning."""
        from pipelex import log as pipelex_log  # ruff: ignore[import-outside-top-level]

        warn_spy = mocker.spy(pipelex_log, "warning")

        stuff_raw: dict[str, object] = {
            "stuff_code": "test",
            "stuff_name": "greeting",
            "concept": {"code": "Text", "domain_code": "native", "description": "Plain text", "structure_class_name": "TextContent"},
            "content": {"text": "Hello!"},
        }

        result = DeliveryExecutor.try_local_hydrate_stuff(stuff_raw)

        assert result is None
        assert warn_spy.call_count == 1
        assert "concept ref string" in str(warn_spy.call_args)

    async def test_try_local_hydrate_stuff_resolves_the_native_concept_without_a_library(self) -> None:
        """A crate-free delivery worker has no current library; a native ref still resolves, from the pinned native set."""
        assert get_current_library_id_or_none() is None

        stuff_raw = {"stuff_code": "test", "stuff_name": "greeting", "concept": "native.Text", "content": {"text": "Hello!"}}

        result = DeliveryExecutor.try_local_hydrate_stuff(stuff_raw)

        assert result is not None
        assert result.concept.concept_ref == "native.Text"
        assert result.concept.structure_class_name == "TextContent"

    @pytest.mark.parametrize("malformed_ref", ["native..Text", "native.", ".Text"])
    async def test_try_local_hydrate_stuff_renders_raw_on_a_malformed_ref(self, malformed_ref: str) -> None:
        """A malformed ref is "not known here" like any other: rendering a result must never fail a delivery.

        Without a current library the ref goes to the native check, which parses it — and a ref with a
        leading, trailing or doubled dot raises there. That raise used to escape this method's own
        handler tuple and kill the delivery before the webhook ever fired.
        """
        assert get_current_library_id_or_none() is None

        stuff_raw = {"stuff_code": "test", "stuff_name": "greeting", "concept": malformed_ref, "content": {"text": "Hello!"}}

        result = DeliveryExecutor.try_local_hydrate_stuff(stuff_raw)

        assert result is None

    async def test_try_local_hydrate_stuff_renders_raw_when_the_current_library_is_gone(self) -> None:
        """The contextvar naming a library is not the same fact as that library still being there.

        A delivery outlives the run it renders, so the binding can survive the library it names. That
        is a race to survive with a raw render, not a reason to fail the delivery.
        """
        library_manager = get_library_manager()
        library_id, _ = library_manager.open_library()
        with scoped_current_library(library_id=library_id):
            library_manager.teardown(library_id=library_id)
            stuff_raw = {"stuff_code": "test", "stuff_name": "greeting", "concept": "native.Text", "content": {"text": "Hello!"}}

            result = DeliveryExecutor.try_local_hydrate_stuff(stuff_raw)

            assert result is None

    async def test_try_local_hydrate_stuff_resolves_through_the_current_library(self) -> None:
        """When a library is current — an in-process run delivering its own result — the ref is resolved there."""
        library_manager = get_library_manager()
        library_id, _ = library_manager.open_library()
        try:
            with scoped_current_library(library_id=library_id):
                stuff_raw = {"stuff_code": "test", "stuff_name": "greeting", "concept": "native.Text", "content": {"text": "Hello!"}}

                result = DeliveryExecutor.try_local_hydrate_stuff(stuff_raw)

                assert result is not None
                assert result.concept is get_concept_library().get_required_concept(concept_ref="native.Text")
                assert isinstance(result.content, TextContent)
        finally:
            library_manager.teardown(library_id=library_id)

    async def test_try_local_hydrate_stuff_within_a_library_falls_back_on_unknown_ref(self, mocker: MockerFixture) -> None:
        """A ref the current library does not hold falls back to the raw render rather than raising."""
        from pipelex import log as pipelex_log  # ruff: ignore[import-outside-top-level]

        debug_spy = mocker.spy(pipelex_log, "debug")
        library_manager = get_library_manager()
        library_id, _ = library_manager.open_library()
        try:
            with scoped_current_library(library_id=library_id):
                stuff_raw = {"stuff_code": "test", "stuff_name": "x", "concept": "dynamic_test.Greeting", "content": {"message": "hi"}}

                result = DeliveryExecutor.try_local_hydrate_stuff(stuff_raw)

                assert result is None
                assert any(call.kwargs.get("fields") == {"concept_ref": "dynamic_test.Greeting"} for call in debug_spy.call_args_list)
        finally:
            library_manager.teardown(library_id=library_id)

    async def test_try_local_hydrate_stuff_resolves_a_dependency_contributed_concept(self) -> None:
        """A concept only a dependency package declares is keyed under its alias, and the bare wire ref still finds it."""
        library_manager = get_library_manager()
        library_id, _ = library_manager.open_library()
        dependency_concept = Concept(
            code="WeightedScore",
            domain_code="delivery_scoring",
            description="the score as the dependency package shapes it",
            structure_class_name="TextContent",
        )
        try:
            with scoped_current_library(library_id=library_id):
                get_concept_library().add_dependency_concept(alias="github.com/mthds/scoring-lib/scoring_lib", concept=dependency_concept)
                stuff_raw = {
                    "stuff_code": "test",
                    "stuff_name": "score",
                    "concept": "delivery_scoring.WeightedScore",
                    "content": {"text": "87"},
                }

                result = DeliveryExecutor.try_local_hydrate_stuff(stuff_raw)

                assert result is not None
                assert result.concept.description == "the score as the dependency package shapes it"
                assert isinstance(result.content, TextContent)
        finally:
            library_manager.teardown(library_id=library_id)

    async def test_try_local_hydrate_stuff_renders_raw_on_an_ambiguous_ref(self, mocker: MockerFixture) -> None:
        """A spelling a host bundle and a dependency share is logged and rendered raw, never bound to one of them.

        This reader must never fail a delivery, so the collision that hydration refuses outright
        degrades here to the same raw-render fallback an unknown ref takes — with the colliding
        keys named in the log so the cause is not invisible.
        """
        from pipelex import log as pipelex_log  # ruff: ignore[import-outside-top-level]

        warn_spy = mocker.spy(pipelex_log, "warning")
        library_manager = get_library_manager()
        library_id, _ = library_manager.open_library()
        try:
            with scoped_current_library(library_id=library_id):
                concept_library = get_concept_library()
                concept_library.add_new_concept(
                    Concept(
                        code="WeightedScore",
                        domain_code="delivery_scoring",
                        description="the HOST's weighted score",
                        structure_class_name="TextContent",
                    )
                )
                concept_library.add_dependency_concept(
                    alias="github.com/mthds/scoring-lib/scoring_lib",
                    concept=Concept(
                        code="WeightedScore",
                        domain_code="delivery_scoring",
                        description="the dependency's weighted score",
                        structure_class_name="TextContent",
                    ),
                )
                stuff_raw = {
                    "stuff_code": "test",
                    "stuff_name": "score",
                    "concept": "delivery_scoring.WeightedScore",
                    "content": {"text": "87"},
                }

                result = DeliveryExecutor.try_local_hydrate_stuff(stuff_raw)

                assert result is None
                logged = " ".join(str(call) for call in warn_spy.call_args_list)
                assert "ambiguous" in logged
                assert "github.com/mthds/scoring-lib/scoring_lib->delivery_scoring.WeightedScore" in logged
        finally:
            library_manager.teardown(library_id=library_id)

    async def test_raw_fallback_html_escapes_special_chars(self, mocker: MockerFixture) -> None:
        """Fallback HTML rendering must escape HTML-special chars to prevent XSS.

        json.dumps does not escape <, >, or &, so a pipeline output containing
        "</pre><script>..." would break out of the <pre> wrapper and execute
        as live HTML when the stored result file is fetched.
        """
        mock_output = _make_output_mock(mocker)
        mock_output.working_memory_raw = {
            "root": {
                "main_stuff": {
                    "stuff_code": "main_stuff",
                    "concept": "dynamic_test.Unknown",
                    "content": {"payload": "</pre><script>alert(1)</script><pre>"},
                }
            },
            "aliases": {},
        }
        mock_output.graph_spec = None

        files = await DeliveryExecutor().generate_result_files(mock_output, read_scope=None)

        html_text = files["main_stuff.html"].data.decode("utf-8")
        assert html_text.startswith("<pre>")
        assert html_text.endswith("</pre>")
        # The injected closing tag must be escaped, not present as live HTML inside the wrapper.
        inner = html_text[len("<pre>") : -len("</pre>")]
        assert "</pre>" not in inner
        assert "<script>" not in inner
        assert "&lt;/pre&gt;" in html_text
        assert "&lt;script&gt;" in html_text

        # JSON file must still contain the unescaped raw content (it's not HTML).
        json_text = files["main_stuff.json"].data.decode("utf-8")
        assert "</pre><script>alert(1)</script><pre>" in json_text

    async def test_generate_result_files_with_pydantic_instances_in_raw(self, mocker: MockerFixture) -> None:
        """working_memory_raw can contain hydrated Pydantic instances after Temporal transit.

        When `dump_for_transport()` runs in a child workflow, it embeds `__class__` metadata
        on ListContent items so the parent can reconstruct them. Kajson's Temporal data
        converter then eagerly rehydrates those dicts back into BaseModel instances on the
        activity worker that runs delivery — even though the typed slot is `dict[str, Any]`.

        `clean_json_dumps()` does not know how to serialize a Pydantic BaseModel, so the
        delivery activity blows up with `TypeError: Object of type PageContent is not JSON
        serializable`. This test pins that scenario.
        """
        from pipelex.core.stuffs.image_content import ImageContent  # ruff: ignore[import-outside-top-level]
        from pipelex.core.stuffs.page_content import PageContent  # ruff: ignore[import-outside-top-level]
        from pipelex.core.stuffs.text_and_images_content import TextAndImagesContent  # ruff: ignore[import-outside-top-level]
        from pipelex.core.stuffs.text_content import TextContent  # ruff: ignore[import-outside-top-level]

        page = PageContent(
            text_and_images=TextAndImagesContent(
                text=TextContent(text="Page 1 contents"),
                images=[ImageContent(url="https://example.com/img.png")],
            ),
        )

        mock_output = _make_output_mock(mocker)
        mock_output.working_memory_raw = {
            "root": {
                "cv_pages": {
                    "stuff_code": "cv_pages",
                    "stuff_name": "cv_pages",
                    "concept": "native.Page",
                    "content": [page],
                }
            },
            "aliases": {"main_stuff": "cv_pages"},
        }
        mock_output.graph_spec = None

        files = await DeliveryExecutor().generate_result_files(mock_output, read_scope=None)

        json_text = files["working_memory.json"].data.decode("utf-8")
        assert "Page 1 contents" in json_text
        assert "https://example.com/img.png" in json_text

    @pytest.mark.builds_problems_without_required_params(
        reason="delivers a run's problem built in the test, without the model and provider of its failure"
    )
    @pytest.mark.parametrize("problem_view", [ProblemView.OPERATOR, ProblemView.CALLER])
    async def test_webhook_includes_the_problem_in_its_own_view_on_failed_status(self, mocker: MockerFixture, problem_view: ProblemView) -> None:
        """A FAILED delivery sends the run's problem in the webhook's own view, which the receiver can rehydrate.

        The operator's webhook reads the diagnostics, the provider's own message among them; a caller's never does.
        """
        mock_client = mocker.AsyncMock()
        mock_response = mocker.MagicMock()
        mock_response.raise_for_status = mocker.Mock()
        mock_client.__aenter__ = mocker.AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = mocker.AsyncMock(return_value=False)
        post_mock = mocker.patch.object(delivery_executor_module, "post_reading_status_only", new=mocker.AsyncMock(return_value=mock_response))
        mocker.patch("pipelex.pipe_run.delivery_executor.httpx.AsyncClient", return_value=mock_client)

        problem = _make_failed_run_problem()

        executor = DeliveryExecutor()
        assignment = DeliveryAssignment(webhooks=[WebhookTarget(url="https://example.com/callback", problem_view=problem_view)])

        await executor.execute(
            pipe_output=None,
            storage_scope="test-user",
            read_scope=None,
            pipeline_run_id="plr-failed",
            delivery_assignment=assignment,
            status=DeliveryStatus.FAILED,
            problem=problem,
        )

        payload = post_mock.call_args.kwargs["json_body"]
        assert payload["status"] == DeliveryStatus.FAILED
        assert "error" in payload, "FAILED webhook must include the run's problem"
        rehydrated = PipelexProblem.model_validate(payload["error"])
        assert rehydrated.code == CoreCode.PROVIDER_RATE_LIMITED
        assert rehydrated.retry_after == 2.5
        match problem_view:
            case ProblemView.OPERATOR:
                assert rehydrated == problem, "the operator's payload must round-trip to the problem itself"
                assert rehydrated.diagnostics is not None
                assert rehydrated.diagnostics.message == "provider returned 429"
            case ProblemView.CALLER:
                assert rehydrated == caller_view_of(problem=problem)
                assert rehydrated.diagnostics is None
                assert "provider returned 429" not in json.dumps(payload["error"])
                assert "429 Too Many Requests" not in json.dumps(payload["error"])

    async def test_caller_webhooks_share_one_projection_that_fails_closed_on_an_unknown_code(self, mocker: MockerFixture) -> None:
        """Every caller webhook reads one caller view, built once, and a code this process does not know keeps no operator step."""
        mock_client = mocker.AsyncMock()
        mock_response = mocker.MagicMock()
        mock_response.raise_for_status = mocker.Mock()
        mock_client.__aenter__ = mocker.AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = mocker.AsyncMock(return_value=False)
        post_mock = mocker.patch.object(delivery_executor_module, "post_reading_status_only", new=mocker.AsyncMock(return_value=mock_response))
        mocker.patch("pipelex.pipe_run.delivery_executor.httpx.AsyncClient", return_value=mock_client)
        projection_spy = mocker.spy(delivery_executor_module, "caller_view_of")

        problem = PipelexProblem.model_validate(ProblemViewsCases.UNKNOWN_OPERATOR_PROBLEM)
        assignment = DeliveryAssignment(
            webhooks=[
                WebhookTarget(url="https://example.com/first", problem_view=ProblemView.CALLER),
                WebhookTarget(url="https://example.com/second", problem_view=ProblemView.CALLER),
                WebhookTarget(url="https://example.com/operator", problem_view=ProblemView.OPERATOR),
            ]
        )

        await DeliveryExecutor().execute(
            pipe_output=None,
            storage_scope="test-user",
            read_scope=None,
            pipeline_run_id="plr-failed",
            delivery_assignment=assignment,
            status=DeliveryStatus.FAILED,
            problem=problem,
        )

        assert projection_spy.call_count == 1
        errors_by_url = {call.kwargs["url"]: call.kwargs["json_body"]["error"] for call in post_mock.call_args_list}
        for caller_url in ("https://example.com/first", "https://example.com/second"):
            caller_error = errors_by_url[caller_url]
            assert caller_error["next_step"] == {"kind": "report", "detail": "Report this problem with its request id."}
            assert "diagnostics" not in caller_error
            assert ProblemViewsCases.PRIVATE_HOST_FILE not in json.dumps(caller_error)
        assert errors_by_url["https://example.com/operator"] == problem.to_wire()

    async def test_webhook_omits_error_when_problem_is_none(self, mocker: MockerFixture) -> None:
        """A completed delivery (no problem) must not introduce an ``error`` field in the payload."""
        mock_client = mocker.AsyncMock()
        mock_response = mocker.MagicMock()
        mock_response.raise_for_status = mocker.Mock()
        mock_client.__aenter__ = mocker.AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = mocker.AsyncMock(return_value=False)
        post_mock = mocker.patch.object(delivery_executor_module, "post_reading_status_only", new=mocker.AsyncMock(return_value=mock_response))
        mocker.patch("pipelex.pipe_run.delivery_executor.httpx.AsyncClient", return_value=mock_client)

        executor = DeliveryExecutor()
        assignment = DeliveryAssignment(webhooks=[WebhookTarget(url="https://example.com/callback")])

        await executor.execute(
            pipe_output=None,
            storage_scope="test-user",
            read_scope=None,
            pipeline_run_id="plr-success",
            delivery_assignment=assignment,
            status=DeliveryStatus.COMPLETED,
        )

        payload = post_mock.call_args.kwargs["json_body"]
        assert payload["status"] == DeliveryStatus.COMPLETED
        assert "error" not in payload

    async def test_webhook_omits_error_when_failed_status_with_none_problem(self, mocker: MockerFixture) -> None:
        """A FAILED delivery with ``problem=None`` must not introduce an ``error`` field in the payload.

        The COMPLETED case is pinned by ``test_webhook_omits_error_when_problem_is_none``,
        but the FAILED case is not — a future regression defaulting ``error`` to ``{}``
        on FAILED would slip through. ``_notify_webhook`` only writes
        ``payload["error"]`` when ``problem is not None``, regardless of status.
        """
        mock_client = mocker.AsyncMock()
        mock_response = mocker.MagicMock()
        mock_response.raise_for_status = mocker.Mock()
        mock_client.__aenter__ = mocker.AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = mocker.AsyncMock(return_value=False)
        post_mock = mocker.patch.object(delivery_executor_module, "post_reading_status_only", new=mocker.AsyncMock(return_value=mock_response))
        mocker.patch("pipelex.pipe_run.delivery_executor.httpx.AsyncClient", return_value=mock_client)

        executor = DeliveryExecutor()
        assignment = DeliveryAssignment(webhooks=[WebhookTarget(url="https://example.com/callback")])

        await executor.execute(
            pipe_output=None,
            storage_scope="test-user",
            read_scope=None,
            pipeline_run_id="plr-failed-no-problem",
            delivery_assignment=assignment,
            status=DeliveryStatus.FAILED,
            problem=None,
        )

        payload = post_mock.call_args.kwargs["json_body"]
        assert payload["status"] == DeliveryStatus.FAILED
        assert "error" not in payload

    async def test_the_storage_completion_line_names_the_run_through_its_context(
        self, mocker: MockerFixture, caplog: pytest.LogCaptureFixture
    ) -> None:
        """The delivery binds the run's identifiers onto the log context, so the completion line carries them as the record's
        own, and its message stays the same on every run.
        """
        mock_storage = mocker.AsyncMock()
        mock_storage.store = mocker.AsyncMock(return_value="pipelex-storage://test-key")
        mocker.patch("pipelex.pipe_run.delivery_executor.get_storage_provider", return_value=mock_storage)

        mock_output = _make_output_mock(mocker)
        mock_output.working_memory_raw = None
        mock_output.working_memory.smart_dump.return_value = {"root": {}, "aliases": {}}
        mock_output.working_memory.resolve_main_stuff.return_value = _make_main_stuff()
        mock_output.graph_spec = None

        with caplog.at_level(logging.INFO, logger=delivery_executor_module.__name__):
            await DeliveryExecutor().execute(
                pipe_output=mock_output,
                storage_scope="test-user",
                read_scope=None,
                pipeline_run_id="plr-storage-req",
                delivery_assignment=DeliveryAssignment(storage=StorageTarget()),
                status=DeliveryStatus.COMPLETED,
                request_id="req-abc-123",
            )

        (record,) = _records_with_message(caplog=caplog, message="Storage delivery completed")
        assert vars(record).get("request_id") == "req-abc-123"
        assert vars(record).get("pipeline_run_id") == "plr-storage-req"
        assert isinstance(vars(record).get("file_count"), int)
        assert vars(record)["file_count"] > 0

    @pytest.mark.builds_problems_without_required_params(
        reason="delivers a run's problem built in the test, without the model and provider of its failure"
    )
    @pytest.mark.parametrize(
        ("status", "has_problem"),
        [
            (DeliveryStatus.COMPLETED, False),
            (DeliveryStatus.FAILED, True),
        ],
    )
    async def test_the_webhook_completion_line_names_the_run_and_the_receiver_host(
        self, mocker: MockerFixture, caplog: pytest.LogCaptureFixture, status: DeliveryStatus, has_problem: bool
    ) -> None:
        """The webhook line carries the run's identifiers from the context, on a failed run with its problem as on a
        completed one, and names the receiver by its host alone: the URL is the caller's, and its path or query may carry
        a credential.
        """
        _mock_webhook_client(mocker)
        webhook_url = "https://hooks.example.com/services/T0SECRET/B0SECRET?token=s3cr3t-callback-token"

        with caplog.at_level(logging.INFO, logger=delivery_executor_module.__name__):
            await DeliveryExecutor().execute(
                pipe_output=None,
                storage_scope="test-user",
                read_scope=None,
                pipeline_run_id="plr-webhook-req",
                delivery_assignment=DeliveryAssignment(webhooks=[WebhookTarget(url=webhook_url)]),
                status=status,
                problem=_make_failed_run_problem() if has_problem else None,
                request_id="req-xyz-789",
            )

        (record,) = _records_with_message(caplog=caplog, message="Webhook delivery completed")
        assert vars(record).get("request_id") == "req-xyz-789"
        assert vars(record).get("pipeline_run_id") == "plr-webhook-req"
        assert vars(record).get("server.address") == "hooks.example.com"
        assert "SECRET" not in json.dumps(vars(record), default=str)
        assert "s3cr3t-callback-token" not in json.dumps(vars(record), default=str)

    async def test_an_unset_request_id_inherits_the_callers_binding(self, mocker: MockerFixture, caplog: pytest.LogCaptureFixture) -> None:
        """A delivery dispatched without an inbound id carries none of its own, and keeps the one its caller bound, if any."""
        _mock_webhook_client(mocker)
        assignment = DeliveryAssignment(webhooks=[WebhookTarget(url="https://example.com/callback")])

        with caplog.at_level(logging.INFO, logger=delivery_executor_module.__name__):
            await DeliveryExecutor().execute(
                pipe_output=None,
                storage_scope="test-user",
                read_scope=None,
                pipeline_run_id="plr-no-req",
                delivery_assignment=assignment,
                status=DeliveryStatus.COMPLETED,
            )
            with log.context(request_id="req-outer"):
                await DeliveryExecutor().execute(
                    pipe_output=None,
                    storage_scope="test-user",
                    read_scope=None,
                    pipeline_run_id="plr-no-req",
                    delivery_assignment=assignment,
                    status=DeliveryStatus.COMPLETED,
                )

        unbound_record, inherited_record = _records_with_message(caplog=caplog, message="Webhook delivery completed")
        assert "request_id" not in vars(unbound_record), "an unset request_id must not be stamped at all"
        assert vars(unbound_record).get("pipeline_run_id") == "plr-no-req"
        assert vars(inherited_record).get("request_id") == "req-outer"

    async def test_webhook_aborts_on_dns_rebind_to_private_ip(self, mocker: MockerFixture) -> None:
        """A callback host that passes literal-IP validation but resolves to a private
        address at delivery time must abort with ``SsrfBlockedError`` — the DNS-rebinding
        guard. The error is a security signal and propagates (it is NOT re-wrapped as a
        ``WebhookDeliveryError``), so the delivery aborts loudly rather than POSTing to an
        internal service. This drives the real ``SsrfGuardedTransport`` (httpx.AsyncClient
        is deliberately NOT mocked here) and aborts before any socket opens.
        """

        def fake_getaddrinfo(*_args: object, **_kwargs: object) -> list[tuple[int, int, int, str, tuple[str, int]]]:
            return [(int(socket.AF_INET), int(socket.SOCK_STREAM), 6, "", ("169.254.169.254", 80))]

        mocker.patch("socket.getaddrinfo", side_effect=fake_getaddrinfo)

        executor = DeliveryExecutor()
        assignment = DeliveryAssignment(webhooks=[WebhookTarget(url="http://attacker.example/cb")])

        with pytest.raises(SsrfBlockedError):
            await executor.execute(
                pipe_output=None,
                storage_scope="test-user",
                read_scope=None,
                pipeline_run_id="plr-ssrf",
                delivery_assignment=assignment,
                status=DeliveryStatus.COMPLETED,
            )

    async def test_webhook_failure_raises(self, mocker: MockerFixture) -> None:
        import httpx  # ruff: ignore[import-outside-top-level]

        mock_client = mocker.AsyncMock()
        mock_client.__aenter__ = mocker.AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = mocker.AsyncMock(return_value=False)
        # The transport's text can quote the caller's webhook URL, a credential in its path included.
        mocker.patch.object(
            delivery_executor_module,
            "post_reading_status_only",
            new=mocker.AsyncMock(side_effect=httpx.ConnectError("Connection refused by https://down.example.com/hook/token-4f9a")),
        )
        mocker.patch("pipelex.pipe_run.delivery_executor.httpx.AsyncClient", return_value=mock_client)

        executor = DeliveryExecutor()
        assignment = DeliveryAssignment(
            webhooks=[WebhookTarget(url="https://down.example.com/hook/token-4f9a")],
        )

        with pytest.raises(WebhookDeliveryError) as exc_info:
            await executor.execute(
                pipe_output=None,
                storage_scope="test-user",
                read_scope=None,
                pipeline_run_id="plr-err",
                delivery_assignment=assignment,
                status=DeliveryStatus.COMPLETED,
            )

        assert str(exc_info.value) == "Webhook delivery failed for pipeline_run_id=plr-err: ConnectError"

    @pytest.mark.builds_problems_without_required_params(reason="the failed run's problem is built in the test, as its sibling tests build it")
    async def test_caller_webhooks_are_sent_even_when_a_host_webhook_fails(self, mocker: MockerFixture) -> None:
        """The host's own webhook failing still raises, but only once each caller webhook was sent its event."""
        mock_client = mocker.AsyncMock()
        mock_client.__aenter__ = mocker.AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = mocker.AsyncMock(return_value=False)
        mocker.patch.object(
            delivery_executor_module, "post_reading_status_only", new=mocker.AsyncMock(side_effect=httpx.ConnectError("Connection refused"))
        )
        mocker.patch("pipelex.pipe_run.delivery_executor.httpx.AsyncClient", return_value=mock_client)
        caller_target = CallerWebhookTarget(url="https://caller.example.com/hook")
        deliver_spy = mocker.patch.object(delivery_executor_module, "deliver_caller_webhooks", new=mocker.AsyncMock())
        problem = _make_failed_run_problem()
        finished_at = datetime(2026, 10, 22, 11, 59, 58, tzinfo=UTC)

        with pytest.raises(WebhookDeliveryError):
            await DeliveryExecutor().execute(
                pipe_output=None,
                storage_scope="test-user",
                read_scope=None,
                pipeline_run_id="plr-host-down",
                delivery_assignment=DeliveryAssignment(
                    webhooks=[WebhookTarget(url="https://completion.example.com/runs")],
                    caller_webhooks=[caller_target],
                ),
                status=DeliveryStatus.FAILED,
                problem=problem,
                finished_at=finished_at,
                extras={"org": "acme"},
            )

        # The one-process delivery runs the caller step once, as the host's first attempt at it.
        deliver_spy.assert_awaited_once_with(
            targets=[caller_target],
            pipeline_run_id="plr-host-down",
            status=DeliveryStatus.FAILED,
            problem=problem,
            finished_at=finished_at,
            extras={"org": "acme"},
            host_attempt=1,
        )

    @pytest.mark.builds_problems_without_required_params(reason="the failed run's problem is built in the test, as its sibling tests build it")
    async def test_the_host_webhook_and_the_caller_webhook_never_mix(self, mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch) -> None:
        """The host's webhook gets the completion notice with its own headers, the caller's the signed event with none of them."""
        host_calls: list[httpx.Request] = []
        caller_calls: list[httpx.Request] = []

        def host_receiver(request: httpx.Request) -> httpx.Response:
            host_calls.append(request)
            return httpx.Response(200)

        def caller_receiver(request: httpx.Request) -> httpx.Response:
            caller_calls.append(request)
            return httpx.Response(204)

        mocker.patch.object(delivery_executor_module, "SsrfGuardedTransport", return_value=httpx.MockTransport(host_receiver))
        mocker.patch.object(caller_webhook_delivery_module, "SsrfGuardedTransport", return_value=httpx.MockTransport(caller_receiver))
        monkeypatch.setenv(caller_webhook_delivery_module.CALLER_WEBHOOK_SECRET_ENV, "whsec_AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8=")

        await DeliveryExecutor().execute(
            pipe_output=None,
            storage_scope="test-user",
            read_scope=None,
            pipeline_run_id="plr-two-hops",
            delivery_assignment=DeliveryAssignment(
                webhooks=[WebhookTarget(url="https://completion.example.com/runs", headers={"X-Completion-Signature": "abc123"})],
                caller_webhooks=[CallerWebhookTarget(url="https://caller.example.com/hook")],
            ),
            status=DeliveryStatus.FAILED,
            problem=_make_failed_run_problem(),
        )

        (host_call,) = host_calls
        assert str(host_call.url) == "https://completion.example.com/runs"
        assert host_call.headers["x-completion-signature"] == "abc123"
        assert "webhook-signature" not in host_call.headers
        assert json.loads(host_call.content)["state"] == DeliveryStatus.FAILED
        (caller_call,) = caller_calls
        assert "x-completion-signature" not in caller_call.headers
        assert set(caller_call.headers) >= {"webhook-id", "webhook-timestamp", "webhook-signature"}
        assert json.loads(caller_call.content)["type"] == "run.finished"

    @pytest.mark.parametrize(("status_code", "is_delivered"), [(200, True), (502, False)])
    async def test_the_host_webhooks_reply_body_is_never_read(self, mocker: MockerFixture, status_code: int, is_delivered: bool) -> None:
        """The host's webhook is judged by its status alone: its reply body, compressed or not, is closed unread."""
        reply_body = WatchedReplyBody(raw=twice_gzipped(data=b"a" * 4096))
        host_calls: list[httpx.Request] = []

        def host_receiver(request: httpx.Request) -> httpx.Response:
            host_calls.append(request)
            return compressed_reply(status_code=status_code, body=reply_body)

        mocker.patch.object(delivery_executor_module, "SsrfGuardedTransport", return_value=httpx.MockTransport(host_receiver))
        delivery = DeliveryExecutor().execute(
            pipe_output=None,
            storage_scope="test-user",
            read_scope=None,
            pipeline_run_id="plr-host-reply",
            delivery_assignment=DeliveryAssignment(webhooks=[WebhookTarget(url="https://completion.example.com/runs")]),
            status=DeliveryStatus.COMPLETED,
        )
        if is_delivered:
            await delivery
        else:
            with pytest.raises(WebhookDeliveryError):
                await delivery

        (host_call,) = host_calls
        assert host_call.headers["accept-encoding"] == "identity"
        assert reply_body.was_read is False
        assert reply_body.was_closed is True

    async def test_no_caller_webhook_means_no_caller_delivery(self, mocker: MockerFixture) -> None:
        deliver_spy = mocker.patch.object(delivery_executor_module, "deliver_caller_webhooks", new=mocker.AsyncMock())
        await DeliveryExecutor().execute(
            pipe_output=None,
            storage_scope="test-user",
            read_scope=None,
            pipeline_run_id="plr-none",
            delivery_assignment=DeliveryAssignment(),
            status=DeliveryStatus.COMPLETED,
        )
        deliver_spy.assert_not_awaited()

    async def test_the_caller_is_sent_its_event_last_once_the_host_step_settled(self, mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch) -> None:
        """The storage and the host's webhook come first, and the caller's event after them, once, saying the run completed."""
        order: list[str] = []
        mock_storage = mocker.AsyncMock()

        def record_store(**_kwargs: object) -> None:
            order.append("storage")

        mock_storage.store = mocker.AsyncMock(side_effect=record_store)
        mocker.patch("pipelex.pipe_run.delivery_executor.get_storage_provider", return_value=mock_storage)
        mock_output = _make_output_mock(mocker)
        mock_output.working_memory_raw = None
        mock_output.working_memory.smart_dump.return_value = {"root": {}, "aliases": {}}
        mock_output.working_memory.resolve_main_stuff.return_value = _make_main_stuff()
        mock_output.graph_spec = None
        caller_bodies: list[dict[str, Any]] = []

        def host_receiver(_request: httpx.Request) -> httpx.Response:
            order.append("host")
            return httpx.Response(200)

        def caller_receiver(request: httpx.Request) -> httpx.Response:
            order.append("caller")
            caller_bodies.append(json.loads(request.content))
            return httpx.Response(204)

        mocker.patch.object(delivery_executor_module, "SsrfGuardedTransport", return_value=httpx.MockTransport(host_receiver))
        mocker.patch.object(caller_webhook_delivery_module, "SsrfGuardedTransport", return_value=httpx.MockTransport(caller_receiver))
        monkeypatch.setenv(caller_webhook_delivery_module.CALLER_WEBHOOK_SECRET_ENV, "whsec_AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8=")

        await DeliveryExecutor().execute(
            pipe_output=mock_output,
            storage_scope="test-user",
            read_scope=None,
            pipeline_run_id="plr-in-order",
            delivery_assignment=DeliveryAssignment(
                storage=StorageTarget(),
                webhooks=[WebhookTarget(url="https://completion.example.com/runs")],
                caller_webhooks=[CallerWebhookTarget(url="https://caller.example.com/hook")],
            ),
            status=DeliveryStatus.COMPLETED,
        )

        assert order[-2:] == ["host", "caller"]
        assert set(order[:-2]) == {"storage"}
        (caller_body,) = caller_bodies
        assert caller_body["data"] == {"pipeline_run_id": "plr-in-order", "status": "completed"}

    async def test_a_storage_failure_tells_the_caller_the_run_failed_with_its_problem(self, mocker: MockerFixture) -> None:
        """A completed run whose results cannot be stored fails, so its caller is told it failed, with the storage's
        problem, and the storage error is raised once the caller was told; the host's webhook is never notified.
        """
        mock_storage = mocker.AsyncMock()
        mock_storage.storage_kind = "s3"
        mock_storage.store = mocker.AsyncMock(side_effect=Exception("S3 down"))
        mocker.patch("pipelex.pipe_run.delivery_executor.get_storage_provider", return_value=mock_storage)
        mock_output = _make_output_mock(mocker)
        mock_output.working_memory_raw = None
        mock_output.working_memory.smart_dump.return_value = {}
        mock_output.working_memory.resolve_main_stuff.return_value = _make_main_stuff()
        mock_output.graph_spec = None
        host_post = mocker.patch("pipelex.pipe_run.delivery_executor.httpx.AsyncClient")
        deliver_spy = mocker.patch.object(delivery_executor_module, "deliver_caller_webhooks", new=mocker.AsyncMock())
        caller_target = CallerWebhookTarget(url="https://caller.example.com/hook")

        with pytest.raises(StorageDeliveryError):
            await DeliveryExecutor().execute(
                pipe_output=mock_output,
                storage_scope="test-user",
                read_scope=None,
                pipeline_run_id="plr-store-down",
                delivery_assignment=DeliveryAssignment(
                    storage=StorageTarget(),
                    webhooks=[WebhookTarget(url="https://completion.example.com/runs")],
                    caller_webhooks=[caller_target],
                ),
                status=DeliveryStatus.COMPLETED,
            )

        host_post.assert_not_called()
        deliver_spy.assert_awaited_once()
        assert deliver_spy.await_args is not None
        delivery_kwargs = deliver_spy.await_args.kwargs
        assert delivery_kwargs["targets"] == [caller_target]
        assert delivery_kwargs["status"] == DeliveryStatus.FAILED
        problem = delivery_kwargs["problem"]
        assert isinstance(problem, PipelexProblem)
        assert problem.code == PipelexErrorCode.STORAGE_UNAVAILABLE
        assert problem.pipeline_run_id == "plr-store-down"
        # The event carries the problem's caller view, which never holds the storage's diagnostics.
        data = caller_webhook_delivery_module.run_finished_data(pipeline_run_id="plr-store-down", status=DeliveryStatus.FAILED, problem=problem)
        assert data["status"] == "failed"
        assert data["error"]["code"] == PipelexErrorCode.STORAGE_UNAVAILABLE
        assert "diagnostics" not in data["error"]

    @pytest.mark.parametrize(
        ("receiver_answer", "expected_params"),
        [
            pytest.param(httpx.Response(503), {"reason": "http_status", "receiver_status": 503}, id="error_status"),
            pytest.param(httpx.ConnectError("Connection refused"), {"reason": "unreachable"}, id="unreachable"),
        ],
    )
    async def test_a_failed_completion_notice_tells_the_caller_the_run_failed_never_completed(
        self, mocker: MockerFixture, receiver_answer: httpx.Response | httpx.ConnectError, expected_params: dict[str, Any]
    ) -> None:
        """A completed run whose completion notice fails ends failed, so its caller is told it failed, with the notice's
        problem, once, and never that it completed.
        """

        def host_receiver(_request: httpx.Request) -> httpx.Response:
            if isinstance(receiver_answer, httpx.ConnectError):
                raise receiver_answer
            return receiver_answer

        mocker.patch.object(delivery_executor_module, "SsrfGuardedTransport", return_value=httpx.MockTransport(host_receiver))
        deliver_spy = mocker.patch.object(delivery_executor_module, "deliver_caller_webhooks", new=mocker.AsyncMock())

        with pytest.raises(WebhookDeliveryError) as raised:
            await DeliveryExecutor().execute(
                pipe_output=None,
                storage_scope="test-user",
                read_scope=None,
                pipeline_run_id="plr-notice-down",
                delivery_assignment=DeliveryAssignment(
                    webhooks=[WebhookTarget(url="https://completion.example.com/runs")],
                    caller_webhooks=[CallerWebhookTarget(url="https://caller.example.com/hook")],
                ),
                status=DeliveryStatus.COMPLETED,
            )

        deliver_spy.assert_awaited_once()
        assert deliver_spy.await_args is not None
        delivery_kwargs = deliver_spy.await_args.kwargs
        assert delivery_kwargs["status"] == DeliveryStatus.FAILED
        problem = delivery_kwargs["problem"]
        assert isinstance(problem, PipelexProblem)
        assert problem.code == PipelexErrorCode.WEBHOOK_DELIVERY_FAILED
        assert problem.params is not None
        assert problem.params.as_wire() == expected_params
        # The run fails with the error the caller was told of.
        assert raised.value.to_problem(view=ProblemView.CALLER).code == PipelexErrorCode.WEBHOOK_DELIVERY_FAILED

    @pytest.mark.builds_problems_without_required_params(reason="the failed run's problem is built in the test, as its sibling tests build it")
    async def test_the_caller_step_runs_on_its_own_for_a_durable_orchestrator(self, mocker: MockerFixture) -> None:
        """The caller step is callable alone, after a host step a durable orchestrator ran as its own step, and passes on
        the orchestrator's own attempt at it, so a step run again continues its events' attempt count.
        """
        deliver_spy = mocker.patch.object(delivery_executor_module, "deliver_caller_webhooks", new=mocker.AsyncMock())
        caller_target = CallerWebhookTarget(url="https://caller.example.com/hook")
        problem = _make_failed_run_problem()
        finished_at = datetime(2026, 10, 22, 11, 59, 58, tzinfo=UTC)
        run_ending = delivery_executor_module.run_ending_after_host_failure(
            status=DeliveryStatus.FAILED,
            problem=problem,
            host_error=WebhookDeliveryError("down").with_params(reason="unreachable"),
            pipeline_run_id="plr-durable",
            request_id=None,
        )
        # A run that had failed keeps its own failure.
        assert run_ending == delivery_executor_module.RunEnding(status=DeliveryStatus.FAILED, problem=problem)

        await DeliveryExecutor().execute_caller_delivery(
            pipeline_run_id="plr-durable",
            delivery_assignment=DeliveryAssignment(caller_webhooks=[caller_target]),
            status=run_ending.status,
            problem=run_ending.problem,
            finished_at=finished_at,
            host_attempt=2,
        )

        deliver_spy.assert_awaited_once_with(
            targets=[caller_target],
            pipeline_run_id="plr-durable",
            status=DeliveryStatus.FAILED,
            problem=problem,
            finished_at=finished_at,
            extras=None,
            host_attempt=2,
        )

    async def test_the_caller_step_refuses_a_host_attempt_below_one(self, mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch) -> None:
        """A host attempt below 1 is the orchestrator's fault: the caller step raises it rather than log it, and sends nothing."""
        caller_calls: list[httpx.Request] = []

        def caller_receiver(request: httpx.Request) -> httpx.Response:
            caller_calls.append(request)
            return httpx.Response(204)

        mocker.patch.object(caller_webhook_delivery_module, "SsrfGuardedTransport", return_value=httpx.MockTransport(caller_receiver))
        monkeypatch.setenv(caller_webhook_delivery_module.CALLER_WEBHOOK_SECRET_ENV, "whsec_AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8=")

        with pytest.raises(ValueError, match="counted from 1"):
            await DeliveryExecutor().execute_caller_delivery(
                pipeline_run_id="plr-durable",
                delivery_assignment=DeliveryAssignment(caller_webhooks=[CallerWebhookTarget(url="https://caller.example.com/hook")]),
                status=DeliveryStatus.COMPLETED,
                problem=None,
                finished_at=datetime(2026, 10, 22, 11, 59, 58, tzinfo=UTC),
                host_attempt=0,
            )

        assert caller_calls == []
