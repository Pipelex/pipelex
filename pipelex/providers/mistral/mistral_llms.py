from mistralai.client.models import BaseModelCard, FTModelCard

from pipelex.cogt.model_backends.backend import InferenceBackend
from pipelex.providers.mistral.mistral_exceptions import MistralModelListingError
from pipelex.providers.mistral.mistral_factory import MistralFactory


def mistral_list_available_models(*, backend: InferenceBackend) -> list[BaseModelCard | FTModelCard]:
    """The models the backend serves, asked of its own endpoint with its own key: a gateway backend lists what the gateway serves."""
    mistral_client = MistralFactory.make_mistral_client(backend=backend)
    models_list_response = mistral_client.models.list()
    # The SDK keeps a card of a type it does not know as raw data, with no id or context length to list it by
    known_models = [model for model in models_list_response.data or [] if isinstance(model, (BaseModelCard, FTModelCard))]
    if not known_models:
        msg = "No models found"
        raise MistralModelListingError(msg)
    return sorted(known_models, key=lambda model: model.id)
