from typing import TYPE_CHECKING, Any

from typing_extensions import override

from pipelex.cogt.templating.template_blueprint import TemplateBlueprint
from pipelex.core.pipes.inputs.input_stuff_specs import InputStuffSpecs
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.core.pipes.variable_multiplicity import parse_concept_with_multiplicity
from pipelex.pipe_machinery.pipe_factory import PipeFactoryProtocol
from pipelex.pipe_operators.img_gen.img_gen_prompt_blueprint import ImgGenPromptBlueprint
from pipelex.pipe_operators.img_gen.pipe_img_gen import PipeImgGen
from pipelex.pipe_operators.img_gen.pipe_img_gen_blueprint import PipeImgGenBlueprint
from pipelex.pipe_operators.shared.template_audio_analyzer import refuse_audio_reads
from pipelex.pipe_operators.shared.template_file_references import analyze_template_file_references, find_dynamic_input_names
from pipelex.tools.jinja2.template_category import TemplateCategory

if TYPE_CHECKING:
    from pipelex.kernel.prompt_references import ImageReference, ImageReferenceKind


class PipeImgGenFactory(PipeFactoryProtocol[PipeImgGenBlueprint, PipeImgGen]):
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
        blueprint: PipeImgGenBlueprint,
    ) -> PipeImgGen:
        # Parse output for multiplicity (may have brackets like "Image[]" or "Image[3]")
        output_parse_result = parse_concept_with_multiplicity(blueprint.output)

        # Convert bracket notation to output_multiplicity (default to 1 if no brackets)
        final_multiplicity = output_parse_result.multiplicity if isinstance(output_parse_result.multiplicity, int) else 1

        # No model listens to audio through a template: a prompt variable reaching an Audio is refused, pointing to PipeTranscribe.
        refuse_audio_reads(
            pipe_code=pipe_code,
            domain_code=domain_code,
            input_specs=blueprint.inputs_concept_specs or {},
            templates=[("prompt", blueprint.prompt), ("negative_prompt", blueprint.negative_prompt)],
            template_category=TemplateCategory.IMG_GEN_PROMPT,
        )

        prompt_blueprint = TemplateBlueprint(
            template=blueprint.prompt,
            category=TemplateCategory.IMG_GEN_PROMPT,
        )
        negative_prompt_blueprint = (
            TemplateBlueprint(
                template=blueprint.negative_prompt,
                category=TemplateCategory.IMG_GEN_PROMPT,
            )
            if blueprint.negative_prompt
            else None
        )

        # Images may be referenced in the positive prompt, the negative prompt or both. A generation prompt
        # presents images only, so the analysis's documents are not read here.
        image_references: list[ImageReference] | None = None
        if blueprint.inputs:
            # Template analyzers read the slot grammar only, so they get the concept-spec projection.
            blueprint_input_specs = blueprint.inputs_concept_specs or {}
            all_image_refs: list[ImageReference] = []
            # A field that holds one image or a list of them has a reference of each kind at the same path
            seen_references: set[tuple[str, ImageReferenceKind]] = set()
            for template_source in (blueprint.prompt, blueprint.negative_prompt):
                if not template_source:
                    continue
                prompt_files = analyze_template_file_references(
                    template_source=template_source,
                    input_specs=blueprint_input_specs,
                    domain_code=domain_code,
                    template_category=TemplateCategory.IMG_GEN_PROMPT,
                )
                for ref in prompt_files.image_references:
                    if (ref.variable_path, ref.kind) not in seen_references:
                        all_image_refs.append(ref)
                        seen_references.add((ref.variable_path, ref.kind))

            image_references = all_image_refs or None

        img_gen_prompt_blueprint = ImgGenPromptBlueprint(
            prompt_blueprint=prompt_blueprint,
            negative_prompt_blueprint=negative_prompt_blueprint,
            image_references=image_references,
            dynamic_input_names=find_dynamic_input_names(input_specs=blueprint.inputs_concept_specs or {}, domain_code=domain_code),
        )

        return PipeImgGen(
            domain_code=domain_code,
            code=pipe_code,
            description=description,
            inputs=inputs,
            output=output,
            output_multiplicity=final_multiplicity,
            img_gen_prompt_blueprint=img_gen_prompt_blueprint,
            img_gen_choice=blueprint.model,
            aspect_ratio=blueprint.aspect_ratio,
            size=blueprint.size,
            is_raw=blueprint.is_raw,
            seed=blueprint.seed,
            background=blueprint.background,
            output_format=blueprint.output_format,
        )
