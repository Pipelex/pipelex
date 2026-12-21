import pytest

from pipelex.pipeline.pipe_run_order import OrderedMethod, PipeRunOrder
from pipelex.runtime_bridge.direct_orchestrator import DirectOrchestrator
from pipelex.runtime_bridge.exceptions import PipelexBridgeDispatchError


class TestDirectOrchestratorStart:
    def test_does_not_support_fire_and_forget(self) -> None:
        """DIRECT is in-process only, so it must advertise no genuine async path."""
        assert DirectOrchestrator().supports_fire_and_forget is False

    @pytest.mark.asyncio
    async def test_start_raises_dispatch_error(self) -> None:
        """start() is unreachable behind the supports_fire_and_forget gate; called directly it must fail loudly, never ack."""
        orchestrator = DirectOrchestrator()
        order = PipeRunOrder(pipeline_run_id="test-run", user_id="test-user", storage_scope="test/scope", read_scope=None)
        method = OrderedMethod(mthds_contents=["domain = 'test'"])
        with pytest.raises(PipelexBridgeDispatchError, match="supports_fire_and_forget"):
            await orchestrator.start(order=order, method=method, delivery_assignment=None)
