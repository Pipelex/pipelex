"""What a transcription worker returns."""

from pydantic import BaseModel, ConfigDict, Field

from pipelex.core.stuffs.transcript_content import TranscriptContent


class TranscriptionResult(BaseModel):
    """What a transcription worker's hook returns: the transcript, and the seconds of audio the provider billed.

    The transcript is the MTHDS standard's `Transcript`: its segments are cut by the worker, from what the model gives,
    and what the model does not give is left empty, never invented. `billed_seconds` is the length the provider says it
    billed, which may exceed the recording's, as a provider that pads the audio bills the padding; the worker base
    rounds it up to a whole second and records it as the call's usage.
    """

    model_config = ConfigDict(frozen=True)

    transcript: TranscriptContent
    billed_seconds: float = Field(ge=0, allow_inf_nan=False)
