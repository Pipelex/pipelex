from datetime import datetime

from pipelex.cogt.extract.extract_report import ExtractTokensUsage
from pipelex.cogt.img_gen.img_gen_report import ImgGenTokensUsage
from pipelex.cogt.judgment.judgment_report import JudgmentTokensUsage
from pipelex.cogt.llm.llm_report import LLMTokensUsage
from pipelex.cogt.search.search_report import SearchTokensUsage
from pipelex.cogt.speech_gen.speech_gen_report import SpeechGenTokensUsage
from pipelex.cogt.transcription.transcription_report import TranscriptionTokensUsage
from pipelex.cogt.usage.cost_category import CostCategory, CostsByCategoryDict
from pipelex.cogt.usage.pricing_unit import PricingUnit
from pipelex.cogt.usage.token_category import NbTokensByCategoryDict, TokenCategory
from pipelex.cogt.usage.usage_cost import record_unit_priced_usage
from pipelex.reporting.reporting_types import AnyTokensUsage
from pipelex.system.job_metadata import JobCategory, JobMetadata, RunMetadata, UnitJobId

RATED_NB_TOKENS: NbTokensByCategoryDict = {
    TokenCategory.INPUT: 1000,
    TokenCategory.INPUT_CACHED: 400,
    TokenCategory.OUTPUT: 250,
}
RATED_UNIT_COSTS: CostsByCategoryDict = {
    CostCategory.INPUT: 2.5,
    CostCategory.INPUT_CACHED: 1.25,
    CostCategory.OUTPUT: 10.0,
}
# (600 non-cached × $2.5/M) + (400 cached × $1.25/M) + (250 output × $10/M), written in the
# exact per-token arithmetic the cost engine performs so equality asserts hold bit-for-bit.
RATED_EXPECTED_COST = 600 * (2.5 / 1_000_000) + 400 * (1.25 / 1_000_000) + 250 * (10.0 / 1_000_000)


# A transcription billed $0.36 an hour, $0.0001 a second, stated as one unit's `input` plus `output`; and a speech
# generation billed $16 per million characters, $0.000016 a character.
TRANSCRIPTION_UNIT_COSTS: CostsByCategoryDict = {CostCategory.INPUT: 0.00006, CostCategory.OUTPUT: 0.00004}
TRANSCRIPTION_BILLED_SECONDS = 62
SPEECH_GEN_UNIT_COSTS: CostsByCategoryDict = {CostCategory.INPUT: 0.000016}
SPEECH_GEN_BILLED_CHARACTERS = 1500


class UsageFixtures:
    """Shared usage fixtures for the wire-record and cost tests.

    The cost-parity test and the wire-record tests read the SAME records, pinning the wire
    ``cost`` to the ``CostRegistry`` totals so the two presentations of the one cost engine
    cannot drift apart.
    """

    @staticmethod
    def full_job_metadata(*, unit_job_id: UnitJobId, job_category: JobCategory) -> JobMetadata:
        """A JobMetadata with EVERY optional field populated, so leak tests prove the trim."""
        return JobMetadata(
            run_metadata=RunMetadata(
                storage_scope="test/scope", read_scope=None, user_id="user-42", pipeline_run_id="plr-fixture", request_id="req-123"
            ),
            pipe_code="analyze_contract",
            session_id="session-abc",
            pipe_run_id="a1b2c3d4e5f60718",
            content_generation_job_id="cgj-9",
            unit_job_id=unit_job_id,
            job_category=job_category,
            started_at=datetime(2026, 7, 19, 10, 0, 0),
            completed_at=datetime(2026, 7, 19, 10, 0, 5),
        )

    @classmethod
    def llm_usage(cls) -> LLMTokensUsage:
        return LLMTokensUsage(
            job_metadata=cls.full_job_metadata(unit_job_id=UnitJobId.LLM_GEN_TEXT, job_category=JobCategory.LLM_JOB),
            inference_model_name="gpt-4o",
            inference_model_id="gpt-4o-2024-11-20",
            nb_tokens_by_category=dict(RATED_NB_TOKENS),
            unit_costs=dict(RATED_UNIT_COSTS),
        )

    @classmethod
    def img_gen_usage(cls) -> ImgGenTokensUsage:
        return ImgGenTokensUsage(
            job_metadata=cls.full_job_metadata(unit_job_id=UnitJobId.IMG_GEN_TEXT_TO_IMAGE, job_category=JobCategory.IMG_GEN_JOB),
            inference_model_name="gpt-image-1",
            inference_model_id="gpt-image-1-2025",
            nb_tokens_by_category=dict(RATED_NB_TOKENS),
            unit_costs=dict(RATED_UNIT_COSTS),
        )

    @classmethod
    def extract_usage(cls) -> ExtractTokensUsage:
        return ExtractTokensUsage(
            job_metadata=cls.full_job_metadata(unit_job_id=UnitJobId.EXTRACT_PAGES, job_category=JobCategory.EXTRACT_JOB),
            inference_model_name="mistral-ocr",
            inference_model_id="mistral-ocr-4-1",
            nb_tokens_by_category=dict(RATED_NB_TOKENS),
            unit_costs=dict(RATED_UNIT_COSTS),
        )

    @classmethod
    def search_usage(cls) -> SearchTokensUsage:
        return SearchTokensUsage(
            job_metadata=cls.full_job_metadata(unit_job_id=UnitJobId.SEARCH_SOURCED_ANSWER, job_category=JobCategory.SEARCH_JOB),
            inference_model_name="sonar-pro",
            inference_model_id="sonar-pro-2025",
            nb_tokens_by_category=dict(RATED_NB_TOKENS),
            unit_costs=dict(RATED_UNIT_COSTS),
        )

    @classmethod
    def judgment_usage(cls) -> JudgmentTokensUsage:
        return JudgmentTokensUsage(
            job_metadata=cls.full_job_metadata(unit_job_id=UnitJobId.JUDGMENT_ANSWER, job_category=JobCategory.JUDGMENT_JOB),
            inference_model_name="jev",
            inference_model_id="jev-1.13.0",
            nb_tokens_by_category=dict(RATED_NB_TOKENS),
            unit_costs=dict(RATED_UNIT_COSTS),
        )

    @classmethod
    def transcription_usage(cls) -> TranscriptionTokensUsage:
        """A transcription priced in seconds: `TRANSCRIPTION_BILLED_SECONDS` of audio, recorded as a worker records them."""
        usage = TranscriptionTokensUsage(
            job_metadata=cls.full_job_metadata(unit_job_id=UnitJobId.TRANSCRIPTION_TRANSCRIBE, job_category=JobCategory.TRANSCRIPTION_JOB),
            inference_model_name="mai-transcribe-2",
            inference_model_id="mai-transcribe-2",
            nb_tokens_by_category={},
            unit_costs=dict(TRANSCRIPTION_UNIT_COSTS),
        )
        record_unit_priced_usage(tokens_usage=usage, pricing_unit=PricingUnit.SECOND, nb_units=TRANSCRIPTION_BILLED_SECONDS)
        return usage

    @classmethod
    def speech_gen_usage(cls) -> SpeechGenTokensUsage:
        """A speech generation priced in characters: `SPEECH_GEN_BILLED_CHARACTERS` spoken, recorded as a worker records them."""
        usage = SpeechGenTokensUsage(
            job_metadata=cls.full_job_metadata(unit_job_id=UnitJobId.SPEECH_GEN_SPEAK, job_category=JobCategory.SPEECH_GEN_JOB),
            inference_model_name="azure-neural-voices",
            inference_model_id="azure-neural-voices",
            nb_tokens_by_category={},
            unit_costs=dict(SPEECH_GEN_UNIT_COSTS),
        )
        record_unit_priced_usage(tokens_usage=usage, pricing_unit=PricingUnit.CHARACTER, nb_units=SPEECH_GEN_BILLED_CHARACTERS)
        return usage

    @classmethod
    def all_variants(cls) -> list[AnyTokensUsage]:
        return [
            cls.llm_usage(),
            cls.img_gen_usage(),
            cls.extract_usage(),
            cls.search_usage(),
            cls.judgment_usage(),
            cls.transcription_usage(),
            cls.speech_gen_usage(),
        ]

    @classmethod
    def unrated_usage(cls) -> LLMTokensUsage:
        """A usage with no rate table (own-GPU model, dry/mock run): wire ``cost`` must be None."""
        usage = cls.llm_usage()
        usage.unit_costs = {}
        return usage

    @classmethod
    def cached_fallback_usage(cls) -> LLMTokensUsage:
        """A usage with cached tokens but no explicit cached rate: the 50%-of-input fallback applies."""
        usage = cls.llm_usage()
        usage.unit_costs = {CostCategory.INPUT: 2.0, CostCategory.OUTPUT: 10.0}
        return usage
