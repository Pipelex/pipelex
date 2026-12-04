from datetime import datetime

from pydantic import BaseModel, Field
from typing_extensions import override

from pipelex.cogt.inference.inference_job_abstract import InferenceJobAbstract
from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
from pipelex.cogt.speech_gen.speech_gen_models import SpeechOutputFormat
from pipelex.cogt.speech_gen.speech_gen_report import SpeechGenTokensUsage
from pipelex.cogt.speech_gen.speech_gen_setting import SPEECH_SPEED_MAX, SPEECH_SPEED_MIN


class SpeechGenJobParams(BaseModel):
    """How the text is spoken: the voice, the pace, and the file format asked for.

    The operator resolves them before it builds the job, a `voice` or a `speed` the step sets overriding the one its
    model setting carries. A voice left unset is the model's own default, and a format left unset the worker's.
    """

    voice: str | None = Field(default=None, min_length=1)
    speed: float | None = Field(default=None, ge=SPEECH_SPEED_MIN, le=SPEECH_SPEED_MAX)
    output_format: SpeechOutputFormat | None = Field(default=None, strict=False)


class SpeechGenJobReport(BaseModel):
    speech_gen_tokens_usage: SpeechGenTokensUsage | None = None


class SpeechGenJob(InferenceJobAbstract):
    """One text to speak, as rendered and exactly as the model is given it.

    The text is plain: no markup in it is interpreted, and a worker whose provider takes markup escapes it. A text
    empty or longer than the model takes is refused by the operator before the job is built.
    """

    text: str = Field(min_length=1)
    job_params: SpeechGenJobParams
    job_report: SpeechGenJobReport = SpeechGenJobReport()

    @override
    def validate_before_execution(self):
        pass

    def speech_gen_job_before_start(self, *, inference_model: InferenceModelSpec):
        self.job_metadata.started_at = datetime.now()

        self.job_report = SpeechGenJobReport()
        self.job_report.speech_gen_tokens_usage = SpeechGenTokensUsage(
            job_metadata=self.job_metadata,
            inference_model_name=inference_model.name,
            unit_costs=inference_model.costs,
            inference_model_id=inference_model.model_id,
            backend_name=inference_model.backend_name,
            nb_tokens_by_category={},
        )

    def speech_gen_job_after_complete(self):
        self.job_metadata.completed_at = datetime.now()
