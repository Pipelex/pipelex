from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel

from pipelex.cogt.usage.cost_category import CostCategory, CostsByCategoryDict
from pipelex.cogt.usage.pricing_unit import PricingUnit
from pipelex.cogt.usage.token_category import NbTokensByCategoryDict, TokenCategory
from pipelex.system.job_metadata import JobMetadata


class SpeechGenTokenCostReportField(StrEnum):
    MODEL_TYPE = "model_type"
    SPEECH_GEN_NAME = "speech_gen_name"
    PLATFORM_SPEECH_GEN_ID = "platform_speech_gen_id"
    NB_TOKENS_INPUT_CACHED = "nb_tokens_input_cached"
    NB_TOKENS_INPUT_NON_CACHED = "nb_tokens_input_non_cached"
    NB_TOKENS_INPUT_JOINED = "nb_tokens_input_joined"
    NB_TOKENS_OUTPUT = "nb_tokens_output"
    COST_INPUT_CACHED = "cost_input_cached"
    COST_INPUT_NON_CACHED = "cost_input_non_cached"
    COST_INPUT_JOINED = "cost_input_joined"
    COST_OUTPUT = "cost_output"

    @staticmethod
    def report_field_for_nb_tokens_by_category(token_category: TokenCategory) -> str:
        return f"nb_tokens_{token_category}"

    @staticmethod
    def report_field_for_cost_by_category(token_category: CostCategory) -> str:
        return f"cost_{token_category}"


class SpeechGenTokenCostReport(BaseModel):
    model_type: Literal["speech_gen"] = "speech_gen"
    job_metadata: JobMetadata
    inference_model_name: str
    platform_model_id: str

    nb_tokens_by_category: NbTokensByCategoryDict
    costs_by_token_category: CostsByCategoryDict

    def as_flat_dictionary(self) -> dict[str, Any]:
        the_dict: dict[str, Any] = {}
        dict_for_job_metadata = self.job_metadata.model_dump(serialize_as_any=True)
        the_dict.update(dict_for_job_metadata)
        dict_for_model: dict[str, Any] = {
            SpeechGenTokenCostReportField.MODEL_TYPE: self.model_type,
            SpeechGenTokenCostReportField.SPEECH_GEN_NAME: self.inference_model_name,
            SpeechGenTokenCostReportField.PLATFORM_SPEECH_GEN_ID: self.platform_model_id,
        }
        the_dict.update(dict_for_model)
        dict_for_nb_tokens = {
            SpeechGenTokenCostReportField.report_field_for_nb_tokens_by_category(token_category): nb_tokens
            for token_category, nb_tokens in self.nb_tokens_by_category.items()
        }
        the_dict.update(dict_for_nb_tokens)
        dict_for_costs = {
            SpeechGenTokenCostReportField.report_field_for_cost_by_category(token_category): cost
            for token_category, cost in self.costs_by_token_category.items()
        }
        the_dict.update(dict_for_costs)
        return the_dict


class SpeechGenTokensUsage(BaseModel):
    """The characters a speech generation spoke, priced per character as a page is.

    The worker base records them with ``record_unit_priced_usage``, as the worker reports them billed, so a character
    is a million tokens in and out and the model's ``costs`` state the price of one character as ``input`` plus
    ``output``. A call that failed before the provider answered records nothing.
    """

    model_type: Literal["speech_gen"] = "speech_gen"
    job_metadata: JobMetadata
    inference_model_name: str
    unit_costs: CostsByCategoryDict
    inference_model_id: str
    # The backend that served the call, which a fallback can make another than the first one tried, so the usage is
    # credited to it even when two backends name the model alike; `None` for a synthetic report no backend made.
    backend_name: str | None = None
    nb_tokens_by_category: NbTokensByCategoryDict
    # What the counts are: characters recorded as a million tokens each, so the rates price one.
    pricing_unit: PricingUnit = PricingUnit.CHARACTER
