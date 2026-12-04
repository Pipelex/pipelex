"""What a kernel transcription call hands back.

The intermediates ride along because the interpreter's execution-graph tracer records them: the whole transcript the
model gave, which a `Text` output reduces to its text, and the `TranscriptionSetting` *after* handle resolution. The
memory contract holds as everywhere else: **the returned `memory` is the result**.

The serialization note on `pipelex.kernel.llm_results` applies here too: `content` is annotated with the base
`StuffContent`, so use `kajson` rather than a plain `model_dump()`.
"""

from pydantic import BaseModel, ConfigDict

from pipelex.cogt.transcription.transcription_setting import TranscriptionSetting
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.transcript_content import TranscriptContent


class TranscriptionStepResult(BaseModel):
    """The outcome of a kernel transcription call.

    `content` is what was stored: the transcript, or its text when the step's output is a `Text`. `transcript` is the
    whole transcript either way.
    """

    model_config = ConfigDict(frozen=True)

    memory: WorkingMemory
    content: StuffContent
    transcript: TranscriptContent
    transcription_setting: TranscriptionSetting
