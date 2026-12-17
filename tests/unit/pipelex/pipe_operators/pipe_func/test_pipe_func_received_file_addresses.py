from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.pipe_operators.func.pipe_func_returned_files import received_file_addresses
from tests.unit.pipelex.pipe_operators.pipe_func.input_files_helpers import memory_holding

RECEIVED_URL = "pipelex-storage://org_abc/uploads/u1/budget.xlsx"
RECEIVED_PUBLIC_URL = "https://files.example.com/signed/budget.xlsx"


class TestReceivedFileAddresses:
    def test_only_the_declared_inputs_are_received(self) -> None:
        memory = memory_holding(
            budget=DocumentContent(url=RECEIVED_URL, public_url=RECEIVED_PUBLIC_URL), other=DocumentContent(url="pipelex-storage://x")
        )

        received = received_file_addresses(working_memory=memory, input_names=["budget", "absent"])

        assert received.holds(url=RECEIVED_URL, public_url=RECEIVED_PUBLIC_URL)
        assert received.holds(url=RECEIVED_URL, public_url=None)
        assert not received.holds(url="pipelex-storage://x", public_url=None)
