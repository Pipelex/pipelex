import re
from collections.abc import Mapping
from typing import Annotated, Any, Literal, Self, cast

from mthds.protocol.pipe_io_contracts import PresenceMarker
from pydantic import Field, field_validator, model_validator
from typing_extensions import override

from pipelex.cogt.transcription.transcription_setting import TranscriptionModelChoice
from pipelex.core.pipes.variable_multiplicity import parse_concept_with_multiplicity
from pipelex.pipe_machinery.pipe_blueprint import InputSlotBlueprint, PipeBlueprint

# A well-formed BCP 47 language tag, by the grammar of RFC 5646 section 2.1: a `langtag` (`fr`, `en-US`, `zh-Hant-TW`,
# `es-419`, `sl-rozaj-biske`, `en-a-bbb`, `de-CH-x-phonebk`), a private-use tag (`x-acme`) or one of the grandfathered
# tags of section 2.2.8 (`i-klingon`, `en-GB-oed`). The check is of the shape, not of the registry: a tag naming no
# registered language passes. Tags are case-insensitive, so letters are matched by character classes rather than an
# inline flag, and the pattern uses only what ECMA-262 shares with Python, because the field publishes it in the JSON
# schema. It is anchored because a JSON schema `pattern` matches anywhere in the string.
_ALPHANUM = "[A-Za-z0-9]"
_LANGUAGE = "(?:[A-Za-z]{2,3}(?:-[A-Za-z]{3}){0,3}|[A-Za-z]{4}|[A-Za-z]{5,8})"
_SCRIPT = "(?:-[A-Za-z]{4})?"
_REGION = "(?:-(?:[A-Za-z]{2}|[0-9]{3}))?"
_VARIANTS = f"(?:-(?:{_ALPHANUM}{{5,8}}|[0-9]{_ALPHANUM}{{3}}))*"
_EXTENSIONS = f"(?:-[0-9A-WY-Za-wy-z](?:-{_ALPHANUM}{{2,8}})+)*"
_PRIVATE_USE = f"[xX](?:-{_ALPHANUM}{{1,8}})+"
_LANGTAG = f"{_LANGUAGE}{_SCRIPT}{_REGION}{_VARIANTS}{_EXTENSIONS}(?:-{_PRIVATE_USE})?"
_GRANDFATHERED_TAGS = (
    # Irregular: not well-formed by the `langtag` grammar.
    "en-GB-oed",
    "i-ami",
    "i-bnn",
    "i-default",
    "i-enochian",
    "i-hak",
    "i-klingon",
    "i-lux",
    "i-mingo",
    "i-navajo",
    "i-pwn",
    "i-tao",
    "i-tay",
    "i-tsu",
    "sgn-BE-FR",
    "sgn-BE-NL",
    "sgn-CH-DE",
    # Regular: well-formed, but their subtags are not registered as what their place says.
    "art-lojban",
    "cel-gaulish",
    "no-bok",
    "no-nyn",
    "zh-guoyu",
    "zh-hakka",
    "zh-min",
    "zh-min-nan",
    "zh-xiang",
)


def _caseless(*, literal: str) -> str:
    """Spell a literal tag as a pattern matching it in any case, without an inline flag.

    A tag holds only letters, digits and hyphens, so the hyphens stay as they are: escaped, they would be an invalid
    escape in an ECMA-262 pattern read in Unicode mode.
    """
    return "".join(f"[{char.upper()}{char.lower()}]" if char.isalpha() else char for char in literal)


_GRANDFATHERED = "(?:" + "|".join(_caseless(literal=tag) for tag in _GRANDFATHERED_TAGS) + ")"
LANGUAGE_TAG_PATTERN = f"^(?:{_LANGTAG}|{_PRIVATE_USE}|{_GRANDFATHERED})$"
_LANGUAGE_TAG_REGEX = re.compile(LANGUAGE_TAG_PATTERN)


class PipeTranscribeBlueprint(PipeBlueprint):
    """Turns a recording into text with a transcription model (MTHDS `mthds-format.md`, "Operator: PipeTranscribe").

    The pipe reads exactly one `Audio` and produces a `Transcript`, which keeps the segments, the speakers and the
    times the model gives, or a `Text`, which keeps the words alone. `language`, `vocabulary` and `speakers` are what
    the step asks of the transcript; `vocabulary` is written in the method and is not a template.
    """

    type: Literal["PipeTranscribe"] = "PipeTranscribe"
    pipe_category: Literal["PipeOperator"] = "PipeOperator"
    inputs: Mapping[str, str | InputSlotBlueprint] = Field(..., min_length=1, max_length=1)  # pyright: ignore[reportIncompatibleVariableOverride, reportGeneralTypeIssues]
    """Required, with exactly one entry, so the generated JSON schema refuses a PipeTranscribe reading no recording or
    several. Whether that one input is an Audio or a refinement of it is the runtime's check (`validate_inputs`)."""
    model: TranscriptionModelChoice | None = None
    language: str | None = Field(default=None, min_length=1, pattern=LANGUAGE_TAG_PATTERN)
    vocabulary: list[Annotated[str, Field(min_length=1)]] | None = Field(default=None, min_length=1)
    speakers: bool = False

    @field_validator("inputs", mode="before")
    @classmethod
    def validate_single_input(cls, inputs: Any) -> Any:
        """Refuse any count but one with the language's own sentence, before the field's `min_length`/`max_length` would."""
        if not isinstance(inputs, Mapping):
            return inputs
        authored = cast("Mapping[Any, Any]", inputs)
        input_names = [str(input_name) for input_name in authored]
        if len(input_names) != 1:
            msg = (
                "A PipeTranscribe reads exactly one input, an Audio or a concept that refines it, "
                f"and this one declares {len(input_names)}: {', '.join(input_names) or 'none'}."
            )
            raise ValueError(msg)
        return authored

    @field_validator("language", mode="before")
    @classmethod
    def validate_language_tag(cls, language: Any) -> Any:
        """Refuse a language that is no tag with the language's own sentence, before the field's `pattern` would."""
        if not isinstance(language, str):
            return language
        if not _LANGUAGE_TAG_REGEX.fullmatch(language):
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
        # The `inputs` field holds exactly one entry (`validate_single_input`), so what is left is that entry's shape.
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
