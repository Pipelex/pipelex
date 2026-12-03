import re
from typing import Annotated, Literal, Self

from mthds.protocol.pipe_io_contracts import PresenceMarker
from pydantic import Field, field_validator, model_validator
from typing_extensions import override

from pipelex.cogt.transcription.transcription_setting import TranscriptionModelChoice
from pipelex.core.pipes.variable_multiplicity import parse_concept_with_multiplicity
from pipelex.pipe_machinery.pipe_blueprint import PipeBlueprint

# A BCP 47 language tag as a method writes one: a primary language subtag of letters, then subtags of letters and
# digits, each joined by a hyphen (`fr`, `en-US`, `zh-Hant-TW`). The check is of the shape, not of the registry.
_LANGUAGE_TAG_PATTERN = re.compile(r"[A-Za-z]{2,8}(-[A-Za-z0-9]{1,8})*")


class PipeTranscribeBlueprint(PipeBlueprint):
    """Turns a recording into text with a transcription model (MTHDS `mthds-format.md`, "Operator: PipeTranscribe").

    The pipe reads exactly one `Audio` and produces a `Transcript`, which keeps the segments, the speakers and the
    times the model gives, or a `Text`, which keeps the words alone. `language`, `vocabulary` and `speakers` are what
    the step asks of the transcript; `vocabulary` is written in the method and is not a template.
    """

    type: Literal["PipeTranscribe"] = "PipeTranscribe"
    pipe_category: Literal["PipeOperator"] = "PipeOperator"
    model: TranscriptionModelChoice | None = None
    language: str | None = None
    vocabulary: list[Annotated[str, Field(min_length=1)]] | None = Field(default=None, min_length=1)
    speakers: bool = False

    @field_validator("language", mode="after")
    @classmethod
    def validate_language_tag(cls, language: str | None) -> str | None:
        if language is None:
            return language
        if not _LANGUAGE_TAG_PATTERN.fullmatch(language):
            msg = f"A PipeTranscribe's `language` is a BCP 47 language tag such as `fr` or `en-US`, and '{language}' is not one."
            raise ValueError(msg)
        return language

    @field_validator("vocabulary", mode="after")
    @classmethod
    def validate_vocabulary_entries(cls, vocabulary: list[str] | None) -> list[str] | None:
        if vocabulary is None:
            return vocabulary
        for entry in vocabulary:
            if not entry.strip():
                msg = "Each entry of a PipeTranscribe's `vocabulary` is a word or a phrase the recording is expected to hold, so none can be blank."
                raise ValueError(msg)
        return vocabulary

    @model_validator(mode="after")
    def validate_single_output(self) -> Self:
        output_parse_result = parse_concept_with_multiplicity(self.output)
        if output_parse_result.multiplicity is not None:
            msg = (
                f"A PipeTranscribe turns one recording into one transcript, so its output carries no multiplicity, and it is '{self.output}'. "
                "To transcribe each recording of a list, map the PipeTranscribe over it with a PipeBatch."
            )
            raise ValueError(msg)
        return self

    @override
    def validate_inputs(self):
        if self.nb_inputs != 1 or self.inputs is None:
            msg = (
                "A PipeTranscribe reads exactly one input, an Audio or a concept that refines it, "
                f"and this one declares {self.nb_inputs}: {', '.join(self.input_names) or 'none'}."
            )
            raise ValueError(msg)
        input_name = self.input_names[0]
        input_parse_result = parse_concept_with_multiplicity(self.inputs_concept_specs[input_name] if self.inputs_concept_specs else "")
        if input_parse_result.multiplicity is not None:
            msg = (
                f"A PipeTranscribe reads one recording, so its input '{input_name}' carries no multiplicity. "
                "To transcribe each recording of a list, map the PipeTranscribe over it with a PipeBatch."
            )
            raise ValueError(msg)
        match input_parse_result.presence:
            case PresenceMarker.OPTIONAL:
                msg = f"A PipeTranscribe has nothing to transcribe without its recording, so its input '{input_name}' cannot be optional."
                raise ValueError(msg)
            case PresenceMarker.PLAIN | PresenceMarker.FORCE:
                pass

    @override
    def validate_output(self):
        pass
