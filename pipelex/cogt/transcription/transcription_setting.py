from typing import Annotated, Union

from pydantic import BeforeValidator

from pipelex.cogt.models.model_reference import ModelReference, parse_model_reference
from pipelex.system.configuration.config_model import ConfigModel


class TranscriptionSetting(ConfigModel):
    """The MTHDS standard's `TranscriptionSetting`: a transcription model, and nothing to tune.

    What a transcription asks for, its language, its vocabulary and whether it tells speakers apart, is the step's,
    never the model setting's, so a preset names a model and describes it.
    """

    model: str
    description: str | None = None

    def desc(self) -> str:
        return f"TranscriptionSetting(model={self.model})"


# TranscriptionModelChoice accepts TranscriptionSetting, ModelReference, or a string (which gets parsed to ModelReference).
# The BeforeValidator ensures that strings are automatically converted to ModelReference during validation;
# ModelReference.model_serializer handles serialization back to the raw string value.
TranscriptionModelChoice = Union[
    TranscriptionSetting,
    Annotated[str | ModelReference, BeforeValidator(parse_model_reference)],
]
