import math
from typing import TYPE_CHECKING, Any, Final, cast

from pydantic import Field, model_validator
from typing_extensions import Self

from pipelex.cogt.img_gen.img_gen_model_rules import ImgGenModelRules
from pipelex.cogt.llm.llm_job_components import ReasoningEffort
from pipelex.cogt.llm.structured_output import StructureMethod
from pipelex.cogt.llm.thinking_mode import ThinkingMode
from pipelex.cogt.model_backends.constraints import ListedConstraint, ValuedConstraint
from pipelex.cogt.model_backends.model_type import ModelType
from pipelex.cogt.speech_gen.speech_gen_models import SpeechOutputFormat
from pipelex.cogt.usage.cost_category import CostsByCategoryDict
from pipelex.system.configuration.config_model import ConfigModel
from pipelex.tools.audio_conversion.audio_converter_protocol import AUDIO_TARGET_PREFERENCE, AudioTarget, AudioTargetFormat
from pipelex.tools.misc.audio_file_types import AUDIO_FORMAT_KEYS
from pipelex.tools.misc.filetype_utils import IMAGE_FORMAT_KEY
from pipelex.tools.typing.pydantic_utils import empty_dict_factory_of, empty_list_factory_of

if TYPE_CHECKING:
    from instructor import Mode as InstructorMode


# The file formats a model spec's `inputs` may declare, as the format keys every format check compares
# (see `format_key_from_mime_type`). An LLM's vision flag stays spelled `images`, outside this vocabulary.
_EXTRACT_FILE_FORMATS: Final[frozenset[str]] = frozenset({"pdf", "docx", "pptx", "xlsx", "html", "md", "csv", "txt", "vtt", "eml", IMAGE_FORMAT_KEY})
_LLM_DOCUMENT_FORMATS: Final[frozenset[str]] = frozenset({"pdf", "docx", "pptx", "xlsx", "html"})
# The kind a transcription model's `inputs` or a speech model's `outputs` names beside its formats.
_AUDIO_KIND_KEY: Final[str] = "audio"
# What a transcription model's `outputs` declares when it tells speakers apart, naming each segment's speaker.
SPEAKERS_OUTPUT_KEY: Final[str] = "speakers"
# The audio file formats a speech generation model's `outputs` may declare, the values of a step's `output_format`.
_SPEECH_OUTPUT_FORMATS: Final[frozenset[str]] = frozenset(speech_output_format.value for speech_output_format in SpeechOutputFormat)


class InferenceModelSpec(ConfigModel):
    backend_name: str
    name: str
    sdk: str
    variant: str | None = None
    model_type: ModelType = Field(strict=False)
    model_id: str
    inputs: list[str] = Field(default_factory=list)
    outputs: list[str] = Field(default_factory=list)
    costs: CostsByCategoryDict = Field(strict=False)
    structure_method: StructureMethod | None = Field(default=None, strict=False)
    thinking_mode: ThinkingMode = Field(strict=False)
    max_tokens: int | None
    max_prompt_images: int | None
    listed_constraints: list[ListedConstraint] = Field(default_factory=empty_list_factory_of(ListedConstraint))
    valued_constraints: dict[ValuedConstraint, Any] = Field(default_factory=empty_dict_factory_of(ValuedConstraint))
    extra_headers: dict[str, str] | None = None
    rules: ImgGenModelRules | None = None
    endpoint_path: str | None = None

    @model_validator(mode="after")
    def validate_thinking_budget_bounds(self) -> Self:
        bounds: dict[ValuedConstraint, int] = {}
        for constraint in (ValuedConstraint.MIN_THINKING_BUDGET, ValuedConstraint.MAX_THINKING_BUDGET):
            value = self.valued_constraints.get(constraint)
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                msg = f"Model '{self.name}' declares {constraint}={value!r}, which must be a non-negative integer"
                raise ValueError(msg)
            bounds[constraint] = value
        min_budget = bounds.get(ValuedConstraint.MIN_THINKING_BUDGET)
        max_budget = bounds.get(ValuedConstraint.MAX_THINKING_BUDGET)
        if min_budget is not None and max_budget is not None and min_budget > max_budget:
            msg = f"Model '{self.name}' declares min_thinking_budget={min_budget} above max_thinking_budget={max_budget}"
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def validate_reasoning_levels(self) -> Self:
        declared: Any = self.valued_constraints.get(ValuedConstraint.REASONING_LEVELS)
        if declared is None:
            return self
        items = cast("list[object]", declared) if isinstance(declared, list) else []
        levels = [item for item in items if isinstance(item, str)]
        if not levels or len(levels) != len(items):
            msg = f"Model '{self.name}' declares reasoning_levels={declared!r}, which must be a non-empty list of reasoning levels"
            raise ValueError(msg)
        scale = [effort.value for effort in ReasoningEffort]
        seen: set[str] = set()
        for level in levels:
            if level not in scale:
                msg = (
                    f"Model '{self.name}' declares reasoning_levels={declared!r}, which names '{level}', not a reasoning level: "
                    f"the levels are {scale}"
                )
                raise ValueError(msg)
            if level in seen:
                msg = f"Model '{self.name}' declares reasoning_levels={declared!r}, which names '{level}' twice"
                raise ValueError(msg)
            seen.add(level)
        return self

    @model_validator(mode="after")
    def validate_audio_constraints(self) -> Self:
        """The audio constraints are well formed: positive bounds, a vocabulary bound of zero or more, voices named."""
        max_duration: Any = self.valued_constraints.get(ValuedConstraint.MAX_AUDIO_DURATION_SECONDS)
        if max_duration is not None and (
            isinstance(max_duration, bool) or not isinstance(max_duration, (int, float)) or not math.isfinite(max_duration) or max_duration <= 0
        ):
            msg = f"Model '{self.name}' declares max_audio_duration_seconds={max_duration!r}, which must be a finite positive number of seconds"
            raise ValueError(msg)
        for constraint, minimum in ((ValuedConstraint.MAX_VOCABULARY_ENTRIES, 0), (ValuedConstraint.MAX_CHARACTERS, 1)):
            value: Any = self.valued_constraints.get(constraint)
            if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < minimum):
                msg = f"Model '{self.name}' declares {constraint}={value!r}, which must be an integer of at least {minimum}"
                raise ValueError(msg)
        voices: Any = self.valued_constraints.get(ValuedConstraint.VOICES)
        if voices is not None:
            items = cast("list[object]", voices) if isinstance(voices, list) else []
            if not items or any(not isinstance(item, str) or not item.strip() for item in items):
                msg = f"Model '{self.name}' declares voices={voices!r}, which must be a non-empty list of voice names"
                raise ValueError(msg)
        self._refuse_unknown_audio_format_keys()
        self._refuse_unreadable_conversion_target()
        return self

    def _refuse_unreadable_conversion_target(self) -> None:
        """Refuse a `conversion_target` that is no format a converter writes, or that the transcription model does not read."""
        declared: Any = self.valued_constraints.get(ValuedConstraint.CONVERSION_TARGET)
        if declared is None:
            return
        if not isinstance(declared, str) or declared not in set(AudioTargetFormat):
            msg = f"Model '{self.name}' declares conversion_target={declared!r}, which must be one of {', '.join(AudioTargetFormat)}"
            raise ValueError(msg)
        match self.model_type:
            case ModelType.TRANSCRIPTION:
                # A model listing no audio format at all reads no converted recording either, so any target is refused.
                readable_formats = self.readable_audio_formats
                if declared not in readable_formats:
                    msg = f"Model '{self.name}' declares conversion_target={declared!r}, a format its inputs {sorted(readable_formats)} do not list"
                    raise ValueError(msg)
            case (
                ModelType.LLM
                | ModelType.TEXT_EXTRACTOR
                | ModelType.IMG_GEN
                | ModelType.SEARCH
                | ModelType.DOC_GEN
                | ModelType.JUDGMENT
                | ModelType.SPEECH_GEN
            ):
                msg = f"Model '{self.name}' declares conversion_target, which only a transcription model reads"
                raise ValueError(msg)

    def _refuse_unknown_audio_format_keys(self) -> None:
        """Refuse a format a transcription model's `inputs` or a speech model's `outputs` spells otherwise than the runtime.

        The format checks compare a recording or a step's `output_format` with the keys a spec declares, so an entry spelled
        another way (`mp4` for `m4a`, `opus` for `ogg`) would be dropped without a word, and the format it meant refused.
        """
        declared: list[str]
        field_name: str
        allowed: frozenset[str]
        match self.model_type:
            case ModelType.TRANSCRIPTION:
                declared, field_name, allowed = self.inputs, "inputs", AUDIO_FORMAT_KEYS | {_AUDIO_KIND_KEY}
            case ModelType.SPEECH_GEN:
                declared, field_name, allowed = self.outputs, "outputs", _SPEECH_OUTPUT_FORMATS | {_AUDIO_KIND_KEY}
            case ModelType.LLM | ModelType.TEXT_EXTRACTOR | ModelType.IMG_GEN | ModelType.SEARCH | ModelType.DOC_GEN | ModelType.JUDGMENT:
                return
        unknown = [entry for entry in declared if entry not in allowed]
        if unknown:
            msg = (
                f"Model '{self.name}' declares {field_name}={declared!r}, whose {unknown!r} is not a format key this runtime reads: "
                f"the keys are {sorted(allowed)}"
            )
            raise ValueError(msg)

    @property
    def reasoning_levels(self) -> tuple[str, ...] | None:
        """The reasoning levels the provider accepts for this model, in the reasoning scale's order, when it declares them."""
        declared: list[str] | None = self.valued_constraints.get(ValuedConstraint.REASONING_LEVELS)
        if declared is None:
            return None
        return tuple(effort.value for effort in ReasoningEffort if effort.value in declared)

    @property
    def min_thinking_budget(self) -> int | None:
        """The smallest manual thinking budget the provider accepts for this model, when it declares one."""
        return self.valued_constraints.get(ValuedConstraint.MIN_THINKING_BUDGET)

    @property
    def max_thinking_budget(self) -> int | None:
        """The largest manual thinking budget the provider accepts for this model, when it declares one."""
        return self.valued_constraints.get(ValuedConstraint.MAX_THINKING_BUDGET)

    @property
    def readable_audio_formats(self) -> frozenset[str]:
        """The audio formats this transcription model reads, as format keys: its declared wav, mp3, flac, ogg, m4a and the rest.

        Empty when the spec declares none, which says nothing of what the model reads: a recording is then not checked.
        """
        return frozenset(self.inputs) & AUDIO_FORMAT_KEYS

    @property
    def audio_conversion_target(self) -> AudioTarget | None:
        """What a recording this transcription model cannot read is converted into, None when nothing it reads can be written.

        The format is the spec's `conversion_target`; when it names none, Ogg Opus if the model reads `ogg`, the
        transcription target every model reads (C3), else the first of MP3, FLAC and WAV it reads. A model whose spec
        lists no audio format has nothing to convert into, since nothing about its recordings is checked either.
        """
        declared: str | None = self.valued_constraints.get(ValuedConstraint.CONVERSION_TARGET)
        if declared is not None:
            return AudioTarget.for_transcription(target_format=AudioTargetFormat(declared))
        readable_formats = self.readable_audio_formats
        for target_format in AUDIO_TARGET_PREFERENCE:
            if target_format in readable_formats:
                return AudioTarget.for_transcription(target_format=target_format)
        return None

    @property
    def tells_speakers_apart(self) -> bool:
        """Whether this transcription model names the speaker of each segment: it declares `speakers` among its `outputs`."""
        return SPEAKERS_OUTPUT_KEY in self.outputs

    @property
    def max_audio_duration_seconds(self) -> float | None:
        """The longest recording this transcription model takes, in seconds, when it declares one."""
        declared: int | float | None = self.valued_constraints.get(ValuedConstraint.MAX_AUDIO_DURATION_SECONDS)
        return float(declared) if declared is not None else None

    @property
    def max_vocabulary_entries(self) -> int | None:
        """The most words this transcription model takes in a vocabulary, 0 when it takes none, when it declares a bound."""
        return self.valued_constraints.get(ValuedConstraint.MAX_VOCABULARY_ENTRIES)

    @property
    def speech_output_formats(self) -> frozenset[str]:
        """The audio formats this speech generation model writes, as `output_format` values: mp3, wav and ogg_opus.

        Empty when the spec declares none, which says nothing of what the model writes: a step's format is then not checked.
        """
        return frozenset(self.outputs) & _SPEECH_OUTPUT_FORMATS

    @property
    def max_speech_characters(self) -> int | None:
        """The longest text this speech generation model speaks in one request, in characters, when it declares one."""
        return self.valued_constraints.get(ValuedConstraint.MAX_CHARACTERS)

    @property
    def speech_voices(self) -> tuple[str, ...] | None:
        """The voices this speech generation model speaks in, when its spec lists them; `None` leaves a voice unchecked."""
        declared: list[str] | None = self.valued_constraints.get(ValuedConstraint.VOICES)
        return tuple(declared) if declared is not None else None

    @property
    def accepts_temperature(self) -> bool:
        """Whether the provider takes a temperature for this model: every LLM worker omits it when the model lists `temperature_unsupported`."""
        return ListedConstraint.TEMPERATURE_UNSUPPORTED not in self.listed_constraints

    @property
    def tag(self) -> str:
        """The model, its SDK, its backend and the provider's model id, as plain text for a message: never Rich markup."""
        return f"{self.name} → [{self.sdk}@{self.backend_name}]({self.model_id})"

    @property
    def desc(self) -> str:
        """The model, its SDK, its backend and the provider's model id, labelled, as plain text for a message: never Rich markup."""
        return f"{self.name} → SDK[{self.sdk}]•Backend[{self.backend_name}]•Model[{self.model_id}]"

    @property
    def is_gen_object_supported(self) -> bool:
        return "structured" in self.outputs

    @property
    def is_vision_supported(self) -> bool:
        return "images" in self.inputs

    @property
    def is_pdf_supported_for_extract(self) -> bool:
        return "pdf" in self.inputs

    @property
    def is_image_supported_for_extract(self) -> bool:
        return "image" in self.inputs

    @property
    def is_web_page_supported_for_extract(self) -> bool:
        return "web_page" in self.inputs

    @property
    def is_caption_supported_for_extract(self) -> bool:
        return "captions" in self.outputs

    @property
    def readable_formats_for_extract(self) -> set[str]:
        """The file formats this extractor reads, as format keys: its declared pdf, docx, pptx, xlsx, html, md, csv, txt, vtt, eml and image.

        `web_page` is not among them: a web-page model fetches its page itself, from a URL, so it is
        not a format a file is checked against.
        """
        return set(self.inputs) & _EXTRACT_FILE_FORMATS

    @property
    def supported_document_types(self) -> set[str]:
        """The document formats this LLM reads, as format keys: its declared pdf, docx, pptx, xlsx and html."""
        return set(self.inputs) & _LLM_DOCUMENT_FORMATS

    @property
    def is_document_supported(self) -> bool:
        """Check if any document type is supported for LLM input."""
        return bool(self.supported_document_types)

    @property
    def is_img2img_supported(self) -> bool:
        """Check if this model supports image-to-image generation (input images)."""
        return "images" in self.inputs

    def get_instructor_mode(self) -> "InstructorMode | None":
        if self.structure_method:
            return self.structure_method.as_instructor_mode()
        else:
            return None
