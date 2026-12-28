from typing import TYPE_CHECKING, Any, Literal, TypeAlias

from mthds.protocol.problem.registry import CoreCode
from pydantic import ValidationError
from typing_extensions import override

from pipelex.base_exceptions import iter_cause_chain
from pipelex.cogt.exceptions import LLMCompletionError, ModelChoiceNotFoundError
from pipelex.cogt.llm.llm_setting import LLMModelChoice, LLMSetting, LLMSettingChoices
from pipelex.cogt.models.model_deck_check import check_llm_choice_with_deck
from pipelex.cogt.models.model_reference import ModelReference
from pipelex.cogt.templating.template_preprocessor import rewrite_template_sigils
from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.domains.domain import SpecialDomain
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.pipes.exceptions import PipeRunError, PipeValidationError
from pipelex.core.pipes.inputs.input_stuff_specs import InputStuffSpecs
from pipelex.core.pipes.inputs.input_stuff_specs_factory import InputStuffSpecsFactory
from pipelex.core.pipes.pipe_output import PipeOutput
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.core.pipes.variable_multiplicity import VariableMultiplicity
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.interpreter_hub import get_concept_library, get_native_concept, get_required_concept
from pipelex.kernel.llm_ops import (
    concrete_llm_model_handle,
    resolve_llm_setting_for_object,
    resolve_llm_setting_for_text,
    run_llm_object,
    run_llm_text,
)
from pipelex.kernel.templating_style_ops import resolve_templating_style
from pipelex.pipe_machinery.template_guard_lint import lint_authored_template
from pipelex.pipe_machinery.validation import is_input_used_by_variables
from pipelex.pipe_operators.llm.llm_prompt_blueprint import LLMPromptBlueprint
from pipelex.pipe_operators.pipe_operator import PipeOperator
from pipelex.pipe_operators.shared.llm_setting_check import refuse_llm_setting_its_model_refuses
from pipelex.pipe_operators.shared.schema_mismatch_params import filling_schema_mismatch_params
from pipelex.pipe_run.pipe_run_params import (
    PipeRunParams,
    output_multiplicity_to_apply,
)
from pipelex.runtime_hub import get_class_registry
from pipelex.system.job_metadata import JobMetadata
from pipelex.system.pipe_run_param_key import PipeRunParamKey
from pipelex.tools.jinja2.exceptions import Jinja2TemplateInvalidError
from pipelex.tools.jinja2.jinja2_parsing import are_authored_templates_trusted
from pipelex.tools.jinja2.jinja2_unknown_names import find_unknown_filters_and_tests
from pipelex.tools.misc.string_utils import get_root_from_dotted_path
from pipelex.tools.templating.templating_style import TemplatingStyle
from pipelex.tools.typing.pydantic_utils import format_validation_error_without_input
from pipelex.validation_error_types import PipeValidationErrorType

if TYPE_CHECKING:
    from pipelex.cogt.llm.llm_prompt_trace import LLMPromptTrace
    from pipelex.kernel.llm_results import StructuringPath


#: A content class, named here because a pipe's `type` field shadows the builtin in its class body.
StuffContentClass: TypeAlias = type[StuffContent]


class PipeLLMOutput(PipeOutput):
    pass


class PipeLLM(PipeOperator[PipeLLMOutput]):
    type: Literal["PipeLLM"] = "PipeLLM"
    llm_prompt_spec: LLMPromptBlueprint
    llm_choices: LLMSettingChoices | None = None
    output_multiplicity: VariableMultiplicity | None = None
    templating_style: TemplatingStyle | None = None

    @override
    def validate_inputs_static(self):
        if self.llm_choices:
            # Checked field by field, in declaration order, so a refusal names the field the author wrote
            # the reference in: `for_text` comes from the blueprint's `model`, `for_object` from its
            # `model_to_structure`. An inline setting table is not a reference and is not looked up.
            for field_name, llm_choice in (("model", self.llm_choices.for_text), ("model_to_structure", self.llm_choices.for_object)):
                if not isinstance(llm_choice, ModelReference):
                    continue
                with self.locating_model_choice(field_name=field_name):
                    check_llm_choice_with_deck(llm_choice=llm_choice)

        # What follows judges the prompts as authored, which a load of templates already judged skips: it reads each
        # prompt again and writes nothing a run reads.
        if are_authored_templates_trusted():
            return

        needed_inputs = self.needed_inputs()
        required_variable_paths = self.required_variables()
        input_names = {input_name for input_name, _ in needed_inputs.items}

        # Check for unused inputs: declared in inputs but not used by any variable path
        for input_name in input_names:
            if not is_input_used_by_variables(input_name, variable_paths=required_variable_paths):
                msg = f"PipeLLM '{self.code}' has input '{input_name}' declared but it is not used in the prompt or system_prompt."
                raise PipeValidationError(
                    message=msg,
                    error_type=PipeValidationErrorType.EXTRANEOUS_INPUT_VARIABLE,
                    domain_code=self.domain_code,
                    pipe_code=self.code,
                    variable_names=[input_name],
                    explanation=f"Input '{input_name}' is declared in inputs but not referenced in prompt/system_prompt.",
                )

        # Check for missing inputs: variable paths in prompt/system_prompt whose root names no input
        for variable_path in required_variable_paths:
            if get_root_from_dotted_path(variable_path) not in input_names:
                msg = f"PipeLLM '{self.code}' uses variable '{variable_path}' in prompt/system_prompt but it is not declared in inputs."
                raise PipeValidationError(
                    message=msg,
                    error_type=PipeValidationErrorType.MISSING_INPUT_VARIABLE,
                    domain_code=self.domain_code,
                    pipe_code=self.code,
                    variable_names=[variable_path],
                    explanation=f"Variable '{variable_path}' is used in prompt/system_prompt but not declared in inputs.",
                )

        # Template lints: no private names, and every reference to a declared-optional input guarded (D7).
        for template_blueprint, template_label in [
            (self.llm_prompt_spec.prompt_blueprint, "prompt"),
            (self.llm_prompt_spec.system_prompt_blueprint, "system_prompt"),
        ]:
            if template_blueprint is None:
                continue
            lint_authored_template(
                pipe_code=self.code,
                domain_code=self.domain_code,
                inputs=self.inputs,
                template_source=template_blueprint.template,
                template_category=template_blueprint.category,
                template_label=template_label,
            )

    @override
    def validate_inputs_with_library(self):
        pass

    @override
    def validate_output_static(self):
        pass

    @override
    def validate_output_with_library(self):
        # TODO: generalize because there are other concepts PipeLLM can't generate, not just images,
        # and PipeLLM is not the only one with this kind of constraints

        # Allow Dynamic output concept as it's flexible and can represent anything
        is_dynamic_output = NativeConceptCode.is_dynamic_concept(concept_code=self.output.concept.code)
        if not is_dynamic_output and get_concept_library().is_compatible(
            tested_concept=self.output.concept,
            wanted_concept=get_native_concept(native_concept=NativeConceptCode.IMAGE),
        ):
            msg = (
                f"The output of the PipeLLM '{self.code}' cannot be compatible with the Image concept. "
                f"The output concept is '{self.output.concept.concept_ref}'. "
                "Use a PipeImgGen if you want to generate images. You can use a PipeLLM to generate the prompt for a PipeImgGen."
            )
            raise PipeValidationError(
                message=msg,
                error_type=PipeValidationErrorType.LLM_OUTPUT_CANNOT_BE_IMAGE,
                domain_code=self.domain_code,
                pipe_code=self.code,
                provided_concept_code=self.output.concept.concept_ref,
            ).with_params(declared=self.output.concept.concept_ref, pipe_type=self.type)

        # A language model writes text, never a recording: speech is a PipeSpeechGen's, which a PipeLLM may write the text of.
        # Strict, so a structure that merely holds an optional Audio field is not mistaken for an Audio.
        audio_concept = get_native_concept(native_concept=NativeConceptCode.AUDIO)
        if not is_dynamic_output and get_concept_library().is_compatible(
            tested_concept=self.output.concept, wanted_concept=audio_concept, strict=True
        ):
            msg = (
                f"The output of the PipeLLM '{self.code}' cannot be an Audio: its output concept is '{self.output.concept.concept_ref}'. "
                "Use a PipeSpeechGen to turn a text into speech. You can use a PipeLLM to write the text it speaks."
            )
            raise PipeValidationError(
                message=msg,
                error_type=PipeValidationErrorType.INADEQUATE_OUTPUT_CONCEPT,
                domain_code=self.domain_code,
                pipe_code=self.code,
                provided_concept_code=self.output.concept.concept_ref,
            ).with_params(declared=self.output.concept.concept_ref, pipe_type=self.type)

        self._refuse_a_setting_its_model_refuses(is_dynamic_output=is_dynamic_output)

    def _refuse_a_setting_its_model_refuses(self, *, is_dynamic_output: bool) -> None:
        """Refuse the model setting this pipe generates its output with when the model it resolves to refuses it.

        A single text is generated with the `model` setting, any other output with the setting for objects:
        `model_to_structure`, else `model`, else the deck's override or default for structured outputs. A
        declared multiplicity sends any output down the object path, a `Dynamic` one included. A single
        `Dynamic` output is checked as text, its default, since the concept it stands for is only known when
        the pipe runs, and a text output a run asks to multiply is generated as objects, which only that run
        knows. A reference the deck does not define is refused when the pipe is built, so it is not looked up
        again here.
        """
        llm_for_text_choice = self.llm_choices.for_text if self.llm_choices else None
        llm_for_object_choice = self.llm_choices.for_object if self.llm_choices else None
        is_structured = not self._generates_single_text(is_dynamic_output=is_dynamic_output)
        llm_choice: LLMModelChoice | None
        field_name: str | None
        try:
            if is_structured:
                llm_setting = resolve_llm_setting_for_object(llm_choice=llm_for_object_choice, llm_choice_for_text=llm_for_text_choice)
                if llm_for_object_choice is not None:
                    llm_choice, field_name = llm_for_object_choice, "model_to_structure"
                elif llm_for_text_choice is not None:
                    llm_choice, field_name = llm_for_text_choice, "model"
                else:
                    llm_choice, field_name = None, None
            else:
                llm_setting = resolve_llm_setting_for_text(llm_choice=llm_for_text_choice)
                llm_choice = llm_for_text_choice
                field_name = "model" if llm_for_text_choice is not None else None
        except ModelChoiceNotFoundError:
            return
        refuse_llm_setting_its_model_refuses(
            pipe_type=self.class_name,
            pipe_code=self.code,
            domain_code=self.domain_code,
            llm_setting=llm_setting,
            llm_choice=llm_choice,
            field_name=field_name,
            is_structured=is_structured,
        )

    def _generates_single_text(self, *, is_dynamic_output: bool) -> bool:
        """Whether the pipe's declared output is generated as one text, on the text path, rather than as objects.

        A single `Dynamic` output counts as text, the concept a run resolves it to when its caller names none.
        """
        is_multiple_output = output_multiplicity_to_apply(
            base_multiplicity=self.output_multiplicity, override_multiplicity=None
        ).is_multiple_outputs_enabled
        if is_multiple_output:
            return False
        return is_dynamic_output or get_concept_library().is_compatible(
            tested_concept=self.output.concept,
            wanted_concept=get_native_concept(NativeConceptCode.TEXT),
            strict=True,
        )

    @override
    def needed_inputs(self, *, visited_pipes: set[str] | None = None) -> InputStuffSpecs:
        needed_inputs = InputStuffSpecsFactory.make_empty()

        for input_name, stuff_spec in self.inputs.items:
            needed_inputs.add_stuff_spec(
                variable_name=input_name,
                concept=stuff_spec.concept,
                multiplicity=stuff_spec.multiplicity,
                presence=stuff_spec.presence,
                optional_items=stuff_spec.optional_items,
            )

        return needed_inputs

    @override
    def required_variables(self) -> set[str]:
        return {variable_name for variable_name in self.llm_prompt_spec.required_variables() if not variable_name.startswith("_")}

    def resolve_dynamic_output_stuff_spec(self, pipe_run_params: PipeRunParams) -> StuffSpec:
        """Return the `StuffSpec` to use for this run. When the pipe's declared output is
        `native.Dynamic`, the actual concept is resolved from the run params (override
        on `pipe_run_params.dynamic_output_concept_ref`, with a legacy fallback on
        `pipe_run_params.params[DYNAMIC_OUTPUT_CONCEPT]`, defaulting to `native.Text`)
        and returned in a copy of `self.output`. Otherwise returns `self.output` unchanged.

        Pure: never mutates `self`. The same pipe instance can therefore be reused across
        runs with different `dynamic_output_concept_ref` values without the first run's
        choice sticking.
        """
        # TODO: DYNAMIC_OUTPUT_CONCEPT should not be a key in `params`; promote to an
        # attribute on PipeRunParams and drop the params-key fallback.
        if self.output.concept.code != NativeConceptCode.DYNAMIC or self.output.concept.domain_code != SpecialDomain.NATIVE:
            return self.output
        output_concept_ref = pipe_run_params.dynamic_output_concept_ref or pipe_run_params.params.get(PipeRunParamKey.DYNAMIC_OUTPUT_CONCEPT)
        if not output_concept_ref:
            output_concept_ref = SpecialDomain.NATIVE + "." + NativeConceptCode.TEXT
        resolved_concept = get_required_concept(
            concept_ref=ConceptFactory.make_concept_ref_with_domain_from_concept_ref_or_code(
                domain_code=self.domain_code,
                concept_ref_or_code=output_concept_ref,
            ),
        )
        return self.output.model_copy(update={"concept": resolved_concept})

    @override
    async def _live_run_operator_pipe(
        self,
        *,
        job_metadata: JobMetadata,
        working_memory: WorkingMemory,
        pipe_run_params: PipeRunParams,
        output_name: str | None = None,
    ) -> PipeLLMOutput:
        # interpret / unwrap the arguments
        output_stuff_spec = self.resolve_dynamic_output_stuff_spec(pipe_run_params=pipe_run_params)

        multiplicity_resolution = output_multiplicity_to_apply(
            base_multiplicity=self.output_multiplicity,
            override_multiplicity=pipe_run_params.output_multiplicity,
        )
        applied_output_multiplicity = multiplicity_resolution.resolved_multiplicity
        is_multiple_output = multiplicity_resolution.is_multiple_outputs_enabled
        fixed_nb_output = multiplicity_resolution.specific_output_count

        # Collect what LLM settings we have for this particular PipeLLM
        llm_for_text_choice: LLMModelChoice | None = None
        llm_for_object_choice: LLMModelChoice | None = None
        if self.llm_choices:
            llm_for_text_choice = self.llm_choices.for_text
            llm_for_object_choice = self.llm_choices.for_object

        # The deck chain is kernel semantics; the settings are derived per run into locals and never
        # cached onto `self`, because the pipe instance is the one the library holds and hands out —
        # a write-back would make its serialized form depend on run order and shadow any later
        # config/deck change with the first run's value.
        llm_setting_main: LLMSetting = resolve_llm_setting_for_text(llm_choice=llm_for_text_choice)
        llm_setting_for_object: LLMSetting = resolve_llm_setting_for_object(
            llm_choice=llm_for_object_choice,
            llm_choice_for_text=llm_for_text_choice,
        )
        templating_style = resolve_templating_style(authored=self.templating_style)
        # Fully resolved, not `llm_setting_*.model`: the deck advances one hop, so a preset lands on another alias and
        # a DRY run could only ever report a half-resolved handle. Resolving here makes the reported model identical
        # whether or not the pipe ran, and names it on an answer that does not fit when no worker attributed one.
        resolved_model = concrete_llm_model_handle(llm_setting_main.model)
        resolved_model_for_object = concrete_llm_model_handle(llm_setting_for_object.model)
        # The concept resolved for this run, which an answer that does not fit names: `self.output` stays `Dynamic`.
        output_concept_ref = output_stuff_spec.concept.concept_ref

        llm_prompt_run_params = PipeRunParams.copy_by_injecting_multiplicity(
            pipe_run_params=pipe_run_params,
            applied_output_multiplicity=applied_output_multiplicity,
        )

        # Resolved here rather than inside the kernel: turning a concept into a class is a library's
        # business, and handing the class over is what spares the kernel a registry read.
        output_class = get_class_registry().get_required_subclass(
            name=output_stuff_spec.concept.structure_class_name,
            base_class=StuffContent,
        )
        prompt_content = self.llm_prompt_spec.to_prompt_content()
        rendered_llm_prompt: LLMPromptTrace
        structuring_path: StructuringPath

        # The library-backed text-vs-object dispatch stays here: the kernel's two entry points are
        # this fork made explicit, and answering it needs a loaded library.
        if (
            get_concept_library().is_compatible(
                tested_concept=output_stuff_spec.concept,
                wanted_concept=get_native_concept(NativeConceptCode.TEXT),
                strict=True,
            )
            and not is_multiple_output
        ):
            with filling_schema_mismatch_params(concept_ref=output_concept_ref, model_handle=resolved_model):
                try:
                    text_result = await run_llm_text(
                        memory=working_memory,
                        prompt_content=prompt_content,
                        llm_setting=llm_setting_main,
                        concept=output_stuff_spec.concept,
                        output_class=output_class,
                        job_metadata=job_metadata,
                        cogt_run_params=pipe_run_params.cogt_run_params,
                        templating_style=templating_style,
                        extra_params=llm_prompt_run_params.params,
                        result_name=output_name,
                        result_code=pipe_run_params.final_stuff_code,
                    )
                except Jinja2TemplateInvalidError as exc:
                    if not exc.template_owner.is_method:
                        # One of Pipelex's own templates failed within the step, such as the deployment's structure prompt:
                        # ours, `runtime.unexpected`, which must not reach the caller as a fault of the method's prompt.
                        raise
                    raise self._make_invalid_prompt_error(invalid_template_error=exc, pipe_run_params=pipe_run_params) from exc
                except LLMCompletionError as exc:
                    location = self._format_error_location(pipe_run_params=pipe_run_params)
                    error_details = self._format_llm_error(exc=exc, settings=[llm_setting_main], output_class=output_class)
                    msg = f"Error generating text with LLM {location}: {error_details}"
                    raise PipeRunError(message=msg, run_mode=pipe_run_params.run_mode, pipe_code=self.code) from exc
                except ValidationError as exc:
                    # Not classified as the caller's fault, here or on the object path below, where an
                    # output the model could not fit to the structure surfaces as `LLMCompletionError`:
                    # whether a model's output fits depends on what the model produced this time.
                    # The refused value is the model's answer, the run's data: the message names its fields and reasons alone.
                    location = self._format_error_location(pipe_run_params=pipe_run_params)
                    error_details = format_validation_error_without_input(validation_error=exc, validated_type=output_class)
                    msg = f"Error generating text content in PipeLLM {location}: {error_details}"
                    raise PipeRunError(message=msg, run_mode=pipe_run_params.run_mode, pipe_code=self.code).with_error_code(
                        CoreCode.MODEL_OUTPUT_SCHEMA_MISMATCH
                    ) from exc
            working_memory = text_result.memory
            rendered_llm_prompt = text_result.rendered_prompt
            structuring_path = text_result.structuring_path
        else:
            with filling_schema_mismatch_params(concept_ref=output_concept_ref, model_handle=resolved_model_for_object):
                try:
                    object_result = await run_llm_object(
                        memory=working_memory,
                        prompt_content=prompt_content,
                        llm_setting=llm_setting_for_object,
                        concept=output_stuff_spec.concept,
                        output_class=output_class,
                        job_metadata=job_metadata,
                        cogt_run_params=pipe_run_params.cogt_run_params,
                        is_multiple_output=is_multiple_output,
                        fixed_nb_output=fixed_nb_output,
                        templating_style=templating_style,
                        extra_params=llm_prompt_run_params.params,
                        result_name=output_name,
                        result_code=pipe_run_params.final_stuff_code,
                    )
                except Jinja2TemplateInvalidError as exc:
                    if not exc.template_owner.is_method:
                        # One of Pipelex's own templates failed within the step, such as the deployment's structure prompt:
                        # ours, `runtime.unexpected`, which must not reach the caller as a fault of the method's prompt.
                        raise
                    raise self._make_invalid_prompt_error(invalid_template_error=exc, pipe_run_params=pipe_run_params) from exc
                except LLMCompletionError as exc:
                    location = self._format_error_location(pipe_run_params=pipe_run_params)
                    error_details = self._format_llm_error(exc=exc, settings=[llm_setting_for_object], output_class=output_class)
                    what_failed = "list of objects" if is_multiple_output else "single object"
                    msg = f"Error generating {what_failed} with direct method {location}: {error_details}"
                    raise PipeRunError(message=msg, run_mode=pipe_run_params.run_mode, pipe_code=self.code) from exc
            working_memory = object_result.memory
            rendered_llm_prompt = object_result.rendered_prompt
            structuring_path = object_result.structuring_path

        # Capture execution data for the graph tracer
        execution_data_dict: dict[str, Any] = {
            "resolved_model": resolved_model,
            "resolved_model_for_object": resolved_model_for_object,
            "is_multiple_output": is_multiple_output,
            # As the leaf handed the prompt back: a text past the trace's bound is its preview, with its size and hash.
            "rendered_system_prompt": rendered_llm_prompt.traced_system_text,
            "rendered_user_prompt": rendered_llm_prompt.traced_user_text,
            "structuring_path": structuring_path,
        }

        self._register_execution_data(job_metadata=job_metadata, execution_data=execution_data_dict)
        return PipeLLMOutput(
            working_memory=working_memory,
            pipeline_run_id=job_metadata.run_metadata.pipeline_run_id,
        )

    def _make_invalid_prompt_error(self, *, invalid_template_error: Jinja2TemplateInvalidError, pipe_run_params: PipeRunParams) -> PipeRunError:
        """The refusal of a method's prompt that cannot render as written, naming the pipe, the prompt field and what Jinja2 refused.

        Such a prompt names a filter or a test its environment does not define inside a branch, which only rendering that
        branch finds, since a prompt is parsed at load and not compiled. The render reports what Jinja2 refused, not
        which prompt it was, so the prompt fields are named by which of them names an unknown filter or test. The
        message never quotes a prompt's text.
        """
        field_names: list[str] = []
        for template_blueprint, template_label in [
            (self.llm_prompt_spec.system_prompt_blueprint, "system_prompt"),
            (self.llm_prompt_spec.prompt_blueprint, "prompt"),
        ]:
            if template_blueprint is None:
                continue
            unknown_names = find_unknown_filters_and_tests(
                template_source=rewrite_template_sigils(template_blueprint.template),
                template_category=template_blueprint.category,
            )
            if unknown_names:
                field_names.append(template_label)
        where = " and its ".join(field_names) if field_names else "prompt"
        fault = invalid_template_error.fault
        msg = f"PipeLLM '{self.code}': its {where} cannot render: {fault}"
        return (
            PipeRunError(message=msg, run_mode=pipe_run_params.run_mode, pipe_code=self.code)
            .with_error_code(CoreCode.METHOD_TEMPLATE_INVALID)
            .with_params(template=where, finding=fault)
        )

    def _format_error_location(self, pipe_run_params: PipeRunParams) -> str:
        return f"in pipe '{pipe_run_params.pipe_stack_str}'"

    def _format_llm_error(self, exc: LLMCompletionError, *, settings: list[LLMSetting], output_class: StuffContentClass) -> str:
        """Format an LLMCompletionError, with any ValidationError in its chain written without the model's answer it refused.

        Its locations name what the output's class names, when it is the class the error came from.
        """
        error_details = str(exc)
        for current_exc in iter_cause_chain(exc):
            if isinstance(current_exc, ValidationError):
                error_details += f"\n{format_validation_error_without_input(validation_error=current_exc, validated_type=output_class)}"
                break
        return f"{error_details}\nLLM settings: {settings}"

    @override
    async def _validate_before_run(
        self, *, job_metadata: JobMetadata, working_memory: WorkingMemory, pipe_run_params: PipeRunParams, output_name: str | None = None
    ):
        pass

    @override
    async def _validate_after_run(
        self, *, job_metadata: JobMetadata, working_memory: WorkingMemory, pipe_run_params: PipeRunParams, output_name: str | None = None
    ):
        pass
