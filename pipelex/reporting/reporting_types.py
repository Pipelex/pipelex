"""Type aliases for reporting token usage across inference backends."""

from typing import Annotated

from pydantic import Field

from pipelex.cogt.extract.extract_report import ExtractTokensUsage
from pipelex.cogt.img_gen.img_gen_report import ImgGenTokensUsage
from pipelex.cogt.judgment.judgment_report import JudgmentTokensUsage
from pipelex.cogt.llm.llm_report import LLMTokensUsage
from pipelex.cogt.search.search_report import SearchTokensUsage
from pipelex.cogt.speech_gen.speech_gen_report import SpeechGenTokensUsage
from pipelex.cogt.transcription.transcription_report import TranscriptionTokensUsage

AnyTokensUsage = Annotated[
    LLMTokensUsage
    | ImgGenTokensUsage
    | ExtractTokensUsage
    | SearchTokensUsage
    | JudgmentTokensUsage
    | TranscriptionTokensUsage
    | SpeechGenTokensUsage,
    Field(discriminator="model_type"),
]
