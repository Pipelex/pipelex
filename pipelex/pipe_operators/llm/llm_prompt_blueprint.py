from typing import Any

from pydantic import BaseModel, Field

from pipelex import log
from pipelex.cogt.llm.llm_prompt import LLMPrompt
from pipelex.cogt.templating.template_blueprint import TemplateBlueprint
from pipelex.kernel.llm_prompt_content import LlmPromptContent, assemble_llm_prompt, templates_read_paths
from pipelex.kernel.prompt_references import DocumentReference, ImageReference
from pipelex.tools.misc.context_provider_abstract import ContextProviderAbstract
from pipelex.tools.misc.string_utils import get_root_from_dotted_path
from pipelex.tools.templating.templating_style import TemplatingStyle


class LLMPromptBlueprint(BaseModel):
    """The parsed form of a PipeLLM's prompt: what `.mthds` declares, before anything is rendered.

    A language artifact — it parses and validates, and it answers which variables a pipe's prompt
    needs, which is what static input checking runs on. Assembling an actual prompt is execution
    semantics and lives in the kernel, so this maps down onto `LlmPromptContent` rather than holding
    a second implementation of it.
    """

    system_prompt_blueprint: TemplateBlueprint | None = None
    prompt_blueprint: TemplateBlueprint | None = None
    user_image_references: list[ImageReference] | None = None
    user_document_references: list[DocumentReference] | None = None
    system_image_references: list[ImageReference] | None = None
    system_document_references: list[DocumentReference] | None = None
    dynamic_input_names: list[str] = Field(default_factory=list)

    @property
    def template_read_paths(self) -> frozenset[str]:
        """The dotted paths through which the two templates read their inputs, each template parsed once per process.

        Their roots are the variables the prompt requires, and the paths themselves tell each step's leaf which stored
        values to load (`LlmPromptContent.read_paths`). The parse is cached by template source
        (`parse_jinja2_read_paths`), never on this blueprint, which crosses a host boundary inside its pipe.
        """
        return templates_read_paths(templates=[self.system_prompt_blueprint, self.prompt_blueprint])

    def required_variables(self) -> set[str]:
        required_variables: set[str] = set()
        if self.user_image_references:
            image_ref_root_names = [get_root_from_dotted_path(ref.variable_path) for ref in self.user_image_references]
            required_variables.update(image_ref_root_names)
        if self.user_document_references:
            doc_ref_root_names = [get_root_from_dotted_path(ref.variable_path) for ref in self.user_document_references]
            required_variables.update(doc_ref_root_names)
        if self.system_image_references:
            system_image_ref_root_names = [get_root_from_dotted_path(ref.variable_path) for ref in self.system_image_references]
            required_variables.update(system_image_ref_root_names)
        if self.system_document_references:
            system_doc_ref_root_names = [get_root_from_dotted_path(ref.variable_path) for ref in self.system_document_references]
            required_variables.update(system_doc_ref_root_names)

        required_variables.update(get_root_from_dotted_path(path) for path in self.template_read_paths)
        return {variable_name for variable_name in required_variables if not variable_name.startswith("_") and variable_name != "place_holder"}

    def to_prompt_content(self) -> LlmPromptContent:
        """The kernel-side view of this blueprint — the same content, addressed by what it does at run time."""
        return LlmPromptContent(
            user_template=self.prompt_blueprint,
            system_template=self.system_prompt_blueprint,
            user_image_references=self.user_image_references,
            user_document_references=self.user_document_references,
            system_image_references=self.system_image_references,
            system_document_references=self.system_document_references,
            dynamic_input_names=self.dynamic_input_names,
            read_paths=self.template_read_paths,
        )

    async def make_llm_prompt(
        self,
        *,
        output_concept_ref: str,
        context_provider: ContextProviderAbstract,
        output_structure_prompt: str | None = None,
        extra_params: dict[str, Any] | None = None,
        templating_style: TemplatingStyle,
    ) -> LLMPrompt:
        llm_prompt = await assemble_llm_prompt(
            prompt_content=self.to_prompt_content(),
            context_provider=context_provider,
            output_structure_prompt=output_structure_prompt,
            extra_params=extra_params,
            templating_style=templating_style,
        )
        user_text_length = len(llm_prompt.user_text) if llm_prompt.user_text else 0
        log.verbose(f"Rendered the LLM prompt for output '{output_concept_ref}': user text of {user_text_length} characters")
        return llm_prompt
