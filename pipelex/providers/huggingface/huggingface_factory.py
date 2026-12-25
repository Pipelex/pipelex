from typing import cast

from huggingface_hub.inference._providers import PROVIDER_OR_POLICY_T

from pipelex.providers.huggingface.huggingface_exceptions import HuggingFaceProviderUnknownError


class HuggingFaceFactory:
    @classmethod
    def make_huggingface_inference_provider(cls, provider_str: str) -> PROVIDER_OR_POLICY_T:
        match provider_str:
            case "cerebras":
                return "cerebras"
            case "cohere":
                return "cohere"
            case "fal-ai":
                return "fal-ai"
            case "featherless-ai":
                return "featherless-ai"
            case "fireworks-ai":
                return "fireworks-ai"
            case "groq":
                return "groq"
            case "hf-inference":
                return "hf-inference"
            case "novita":
                return "novita"
            case "nscale":
                return "nscale"
            case "openai":
                return "openai"
            case "publicai":
                return "publicai"
            case "replicate":
                return "replicate"
            case "scaleway":
                return "scaleway"
            case "together":
                return "together"
            case "zai-org":
                return "zai-org"
            case "black-forest-labs" | "clarifai" | "hyperbolic" | "nebius" | "sambanova":
                # Only earlier clients of the range the extra accepts know these
                return cast("PROVIDER_OR_POLICY_T", provider_str)
            case "auto":
                return "auto"
            case _:
                msg = f"Unknown Hugging Face inference provider: {provider_str}"
                raise HuggingFaceProviderUnknownError(msg)
