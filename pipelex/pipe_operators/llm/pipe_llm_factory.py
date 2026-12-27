from typing import Any

import jinja2
from mthds.protocol.problem.registry import CoreCode
from pydantic import ValidationError
from typing_extensions import override

from pipelex.cogt.llm.llm_setting import LLMSettingChoices
from pipelex.cogt.templating.template_blueprint import TemplateBlueprint
from pipelex.core.pipes.inputs.input_stuff_specs import InputStuffSpecs
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.core.pipes.variable_multiplicity import make_variable_multiplicity, parse_concept_with_multiplicity
from pipelex.interpreter_hub import get_optional_domain
from pipelex.pipe_machinery.pipe_factory import PipeFactoryProtocol
from pipelex.pipe_operators.llm.exceptions import PipeLLMFactoryError
from pipelex.pipe_operators.llm.llm_prompt_blueprint import LLMPromptBlueprint
from pipelex.pipe_operators.llm.pipe_llm import PipeLLM
from pipelex.pipe_operators.llm.pipe_llm_blueprint import PipeLLMBlueprint
from pipelex.pipe_operators.shared.template_audio_analyzer import describe_audio_variable_finding, find_audio_variable_paths
from pipelex.pipe_operators.shared.template_file_references import analyze_template_file_references, find_dynamic_input_names
from pipelex.tools.jinja2.template_category import TemplateCategory
from pipelex.tools.templating.templating_style import TagStyle, TemplatingStyle


def _describe_template_syntax_error(*, validation_error: ValidationError) -> str:
    """Say where a prompt fails to parse, in words that owe nothing to the prompt.

    The description is the ``finding`` parameter of a ``PipeLLMFactoryError``'s problem, which reaches the caller, and
    the prompt it is about may not be the caller's: a pipe
    with no system prompt of its own inherits its domain's, which a host's library may have declared.
    Every layer between Jinja2 and this factory appends the template source to its message, and Jinja2's
    own diagnosis quotes the token it stopped at (an unknown tag's name, an unexpected word), so no text
    of the error can be passed on. The parser's line, counted within the prompt, is what locates the fault.
    """
    for error_details in validation_error.errors():
        cause: BaseException | None = error_details.get("ctx", {}).get("error")
        while cause is not None:
            if isinstance(cause, jinja2.exceptions.TemplateSyntaxError):
                return f"it does not parse at line {cause.lineno} of that prompt"
            cause = cause.__cause__
    return "it does not parse"


class PipeLLMFactory(PipeFactoryProtocol[PipeLLMBlueprint, PipeLLM]):
    @classmethod
    @override
    def make(
        cls,
        *,
        pipe_category: Any,
        pipe_type: str,
        pipe_code: str,
        domain_code: str,
        description: str,
        inputs: InputStuffSpecs,
        output: StuffSpec,
        blueprint: PipeLLMBlueprint,
    ) -> PipeLLM:
        system_prompt = blueprint.system_prompt
        if not system_prompt and (domain_obj := get_optional_domain(domain_code=domain_code)):
            system_prompt = domain_obj.system_prompt

        system_prompt_jinja2_blueprint: TemplateBlueprint | None = None
        if system_prompt:
            try:
                system_prompt_jinja2_blueprint = TemplateBlueprint(
                    template=system_prompt,
                    category=TemplateCategory.LLM_PROMPT,
                )
            except ValidationError as exc:
                # The system prompt is the pipe's own, or else its domain's: name the one that failed.
                prompt_owner = "system prompt" if blueprint.system_prompt else f"system prompt of domain '{domain_code}', which it inherits,"
                diagnosis = _describe_template_syntax_error(validation_error=exc)
                error_msg = f"Template syntax error in the {prompt_owner} for pipe '{pipe_code}' in domain '{domain_code}': {diagnosis}."
                raise PipeLLMFactoryError(error_msg).with_params(pipe=pipe_code, template="system_prompt", finding=diagnosis) from exc

        user_text_jinja2_blueprint: TemplateBlueprint | None = None
        if blueprint.prompt:
            try:
                user_text_jinja2_blueprint = TemplateBlueprint(
                    template=blueprint.prompt,
                    category=TemplateCategory.LLM_PROMPT,
                )
            except ValidationError as exc:
                # `TemplateBlueprint` reports a template that does not parse as a pydantic validation error.
                diagnosis = _describe_template_syntax_error(validation_error=exc)
                error_msg = f"Template syntax error in the prompt for pipe '{pipe_code}' in domain '{domain_code}': {diagnosis}."
                raise PipeLLMFactoryError(error_msg).with_params(pipe=pipe_code, template="prompt", finding=diagnosis) from exc

        # Template analyzers read the slot grammar only, so they get the concept-spec projection.
        blueprint_input_specs = blueprint.inputs_concept_specs or {}

        # A language model does not listen to audio: a prompt variable reaching an Audio is refused, pointing to PipeTranscribe.
        # The system prompt checked is the one the pipe renders, its own or else its domain's, which the pipe's inputs fill alike.
        system_prompt_is_inherited = bool(system_prompt) and not blueprint.system_prompt
        for template_field, template_source in (("system_prompt", system_prompt), ("prompt", blueprint.prompt)):
            if not template_source or not blueprint_input_specs:
                continue
            audio_paths = find_audio_variable_paths(template_source=template_source, input_specs=blueprint_input_specs, domain_code=domain_code)
            if audio_paths:
                finding = describe_audio_variable_finding(variable_path=audio_paths[0])
                if template_field == "system_prompt" and system_prompt_is_inherited:
                    template_owner = f"system prompt of domain '{domain_code}', which pipe '{pipe_code}' inherits,"
                    field_path = "system_prompt"
                else:
                    template_owner = f"{template_field} of pipe '{pipe_code}' in domain '{domain_code}'"
                    field_path = f"pipe.{pipe_code}.{template_field}"
                error_msg = f"The {template_owner} reads an Audio: {finding}."
                raise (
                    PipeLLMFactoryError(error_msg)
                    .with_error_code(CoreCode.METHOD_SCHEMA_VIOLATION)
                    .with_params(field_path=field_path, finding=finding)
                )

        # The user and system prompts are analyzed apart, each keeping its own references; the assembly
        # registers the system prompt's first and numbers both prompts' files in one sequence.
        user_files = (
            analyze_template_file_references(template_source=blueprint.prompt, input_specs=blueprint_input_specs, domain_code=domain_code)
            if blueprint.prompt and blueprint.inputs
            else None
        )
        system_files = (
            analyze_template_file_references(template_source=system_prompt, input_specs=blueprint_input_specs, domain_code=domain_code)
            if system_prompt and blueprint.inputs
            else None
        )

        llm_prompt_spec = LLMPromptBlueprint(
            system_prompt_blueprint=system_prompt_jinja2_blueprint,
            prompt_blueprint=user_text_jinja2_blueprint,
            user_image_references=(user_files.image_references or None) if user_files else None,
            user_document_references=(user_files.document_references or None) if user_files else None,
            system_image_references=(system_files.image_references or None) if system_files else None,
            system_document_references=(system_files.document_references or None) if system_files else None,
            dynamic_input_names=find_dynamic_input_names(input_specs=blueprint_input_specs, domain_code=domain_code),
        )

        llm_choices = LLMSettingChoices(
            for_text=blueprint.model,
            for_object=blueprint.model_to_structure,
        )

        # Parse output for multiplicity (may have brackets like "Text[]" or "Text[3]")
        output_parse_result = parse_concept_with_multiplicity(blueprint.output)

        # Convert bracket notation to output_multiplicity
        output_multiplicity = make_variable_multiplicity(
            nb_items=output_parse_result.multiplicity if isinstance(output_parse_result.multiplicity, int) else None,
            multiple_items=output_parse_result.multiplicity if isinstance(output_parse_result.multiplicity, bool) else None,
        )

        # The authored union narrows here: a bare tag style widens into a full style, so the runtime
        # pipe holds one shape and nothing downstream re-interprets the shorthand.
        templating_style: TemplatingStyle | None
        match blueprint.templating_style:
            case None:
                templating_style = None
            case TagStyle():
                templating_style = TemplatingStyle(tag_style=blueprint.templating_style)
            case TemplatingStyle():
                templating_style = blueprint.templating_style

        return PipeLLM(
            domain_code=domain_code,
            code=pipe_code,
            description=description,
            inputs=inputs,
            output=output,
            llm_prompt_spec=llm_prompt_spec,
            llm_choices=llm_choices,
            output_multiplicity=output_multiplicity,
            templating_style=templating_style,
        )
