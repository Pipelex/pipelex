from typing import Annotated, Union

from pydantic import BeforeValidator, Field

from pipelex.cogt.models.model_reference import ModelReference, parse_model_reference
from pipelex.system.configuration.config_model import ConfigModel

#: The slowest and the fastest pace of speech the MTHDS standard allows, relative to the voice's normal pace.
SPEECH_SPEED_MIN = 0.5
SPEECH_SPEED_MAX = 2.0


class SpeechGenSetting(ConfigModel):
    """The MTHDS standard's `SpeechGenSetting`: a speech generation model, with the voice and the pace it speaks at.

    A preset combines a model, a voice and its settings. A `voice` or a `speed` the step sets overrides the one the
    setting carries, which the operator decides before it builds the job.
    """

    model: str
    voice: str | None = Field(default=None, min_length=1)
    speed: float | None = Field(default=None, ge=SPEECH_SPEED_MIN, le=SPEECH_SPEED_MAX)
    description: str | None = None

    def desc(self) -> str:
        return f"SpeechGenSetting(model={self.model}, voice={self.voice}, speed={self.speed})"


# SpeechGenModelChoice accepts SpeechGenSetting, ModelReference, or a string (which gets parsed to ModelReference).
# The BeforeValidator ensures that strings are automatically converted to ModelReference during validation;
# ModelReference.model_serializer handles serialization back to the raw string value.
SpeechGenModelChoice = Union[
    SpeechGenSetting,
    Annotated[str | ModelReference, BeforeValidator(parse_model_reference)],
]
