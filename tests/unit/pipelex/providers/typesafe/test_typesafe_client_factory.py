import pytest
from pytest_mock import MockerFixture

from pipelex.cogt.model_backends.backend import InferenceBackend
from pipelex.providers.typesafe.typesafe_client_factory import make_typesafe_client
from pipelex.providers.typesafe.typesafe_exceptions import TypesafeError


class TestTypesafeClientFactory:
    @pytest.mark.parametrize("api_key", [None, ""], ids=["absent", "empty"])
    def test_it_refuses_a_backend_without_a_usable_key(self, api_key: str | None) -> None:
        """An empty key is no key: the SDK would send `Bearer ` and fail as a retried connection error."""
        backend = InferenceBackend(name="typesafe", endpoint=None, api_key=api_key)

        with pytest.raises(TypesafeError, match="no API key"):
            make_typesafe_client(backend=backend)

    def test_request_compression_is_off_whatever_the_interpreter(self, mocker: MockerFixture) -> None:
        """The SDK compresses by default wherever zstd is available, which would make the wire depend on the Python running it."""
        client_class = mocker.patch("pipelex.providers.typesafe.typesafe_client_factory.AsyncTypeSafeClient")
        backend = InferenceBackend(name="typesafe", endpoint=None, api_key="not-a-real-key")

        make_typesafe_client(backend=backend)

        client_class.assert_called_once()
        assert client_class.call_args.kwargs["compression"] is False
