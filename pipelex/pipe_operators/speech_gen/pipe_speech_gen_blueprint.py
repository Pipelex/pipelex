from typing import Any, Literal, Self

from pydantic import Field, field_validator, model_validator
from typing_extensions import override

from pipelex.cogt.speech_gen.speech_gen_models import SpeechOutputFormat
from pipelex.cogt.speech_gen.speech_gen_setting import SPEECH_SPEED_MAX, SPEECH_SPEED_MIN, SpeechGenModelChoice
from pipelex.cogt.templating.exceptions import TemplateSigilSyntaxError
from pipelex.cogt.templating.template_preprocessor import preprocess_template
from pipelex.core.pipes.variable_multiplicity import parse_concept_with_multiplicity
from pipelex.pipe_machinery.pipe_blueprint import PipeBlueprint
from pipelex.pipe_machinery.validation import check_inputs_match_variables
from pipelex.tools.jinja2.exceptions import Jinja2TemplateSyntaxError
from pipelex.tools.jinja2.jinja2_parsing import are_authored_templates_trusted, check_jinja2_parsing
from pipelex.tools.jinja2.jinja2_required_variables import detect_jinja2_required_variables
from pipelex.tools.jinja2.template_category import TemplateCategory
from pipelex.tools.misc.string_utils import get_root_from_dotted_path


class PipeSpeechGenBlueprint(PipeBlueprint):
    """Turns a text into spoken audio with a speech generation model (MTHDS `mthds-format.md`, "Operator: PipeSpeechGen").

    `text` is a template over the pipe's inputs, rendered as plain text with no tags and spoken as rendered. `voice` and
    `speed` override the ones the model reference sets, and `output_format` asks for a file format.
    """

    type: Literal["PipeSpeechGen"] = "PipeSpeechGen"
    pipe_category: Literal["PipeOperator"] = "PipeOperator"
    text: str = Field(min_length=1)
    model: SpeechGenModelChoice | None = None
    voice: str | None = Field(default=None, min_length=1)
    speed: float | None = Field(default=None, ge=SPEECH_SPEED_MIN, le=SPEECH_SPEED_MAX)
    output_format: SpeechOutputFormat | None = Field(default=None, strict=False)

    @field_validator("text", mode="before")
    @classmethod
    def validate_text_not_empty(cls, text: Any) -> Any:
        """Refuse an empty or blank text with the language's own sentence, before the field's `min_length` would."""
        if not isinstance(text, str):
            return text
        if not text.strip():
            msg = "A PipeSpeechGen speaks its `text`, so its `text` cannot be empty."
            raise ValueError(msg)
        return text

    @field_validator("voice", mode="after")
    @classmethod
    def validate_voice_not_blank(cls, voice: str | None) -> str | None:
        if voice is not None and not voice.strip():
            msg = "A PipeSpeechGen's `voice` names a voice of its model, so it cannot be blank."
            raise ValueError(msg)
        return voice

    @model_validator(mode="after")
    def validate_single_output(self) -> Self:
        if parse_concept_with_multiplicity(self.output).multiplicity is not None:
            msg = (
                f"A PipeSpeechGen speaks one text into one recording, so its output carries no multiplicity, and it is '{self.output}'. "
                "To speak each text of a list, map the PipeSpeechGen over it with a PipeBatch."
            )
            raise ValueError(msg)
        return self

    @override
    def validate_inputs(self):
        # Whether the text reads exactly the declared inputs is a judgment of what the author wrote, made where the method
        # was validated: a build of templates already judged (`trusting_authored_templates`) skips it.
        if are_authored_templates_trusted():
            return
        template_category = TemplateCategory.BASIC
        declared_inputs: set[str] = set(self.inputs.keys()) if self.inputs else set()
        try:
            preprocessed_template = preprocess_template(self.text, declared_inputs=declared_inputs)
        except TemplateSigilSyntaxError as exc:
            msg = f"Template sigil error in PipeSpeechGen text: {exc}"
            raise ValueError(msg) from exc
        try:
            check_jinja2_parsing(template_source=preprocessed_template, template_category=template_category)
        except Jinja2TemplateSyntaxError as exc:
            msg = f"Could not parse the text template of PipeSpeechGen: {exc}"
            raise ValueError(msg) from exc
        full_paths = detect_jinja2_required_variables(template_category=template_category, template_source=preprocessed_template)
        # Names starting with an underscore are internal and never count as read inputs
        variable_paths = {path for path in full_paths if not get_root_from_dotted_path(path).startswith("_")}
        check_inputs_match_variables(
            declared_inputs=declared_inputs,
            variable_paths=variable_paths | self.output_filename_variable_paths(),
            reader=self.reader_with_output_filename(reader="text"),
        )

    @override
    def validate_output(self):
        pass
