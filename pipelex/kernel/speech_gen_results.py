"""What a kernel speech generation call hands back.

The rendered text, exactly as the model was given it, rides along with the `SpeechGenSetting` *after* handle
resolution and the job parameters the step resolved, because the interpreter's execution-graph tracer records them.
The memory contract holds as everywhere else: **the returned `memory` is the result**.

The serialization note on `pipelex.kernel.llm_results` applies here too: `content` is annotated with the base
`StuffContent`, so use `kajson` rather than a plain `model_dump()`.
"""

from pydantic import BaseModel, ConfigDict

from pipelex.cogt.speech_gen.speech_gen_job import SpeechGenJobParams
from pipelex.cogt.speech_gen.speech_gen_setting import SpeechGenSetting
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.stuffs.stuff_content import StuffContent


class SpeechGenStepResult(BaseModel):
    """The outcome of a kernel speech generation call: `content` is the generated `Audio`, re-validated onto the output's class."""

    model_config = ConfigDict(frozen=True)

    memory: WorkingMemory
    content: StuffContent
    rendered_text: str
    speech_gen_setting: SpeechGenSetting
    job_params: SpeechGenJobParams
