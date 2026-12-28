from typing import Any, Literal

from pydantic import Field
from typing_extensions import override

from pipelex.base_exceptions import PipelexUnexpectedError
from pipelex.cogt.content_generation.dry_run_factory import DryRunFactory
from pipelex.cogt.content_generation.mock_draws import scoped_mock_draws
from pipelex.cogt.templating.template_preprocessor import rewrite_template_sigils
from pipelex.config import get_config
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.pipes.declared_item_count import spend_dry_run_mock_items
from pipelex.core.pipes.dry_run_mock_threads import run_dry_run_mock_build
from pipelex.core.pipes.exceptions import PipeValidationError
from pipelex.core.pipes.inputs.input_stuff_specs import InputStuffSpecs
from pipelex.core.pipes.inputs.input_stuff_specs_factory import InputStuffSpecsFactory
from pipelex.core.pipes.pipe_output import PipeOutput
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.interpreter_hub import get_concept_library, get_native_concept
from pipelex.kernel.compose_ops import run_compose_template
from pipelex.kernel.stored_value_ops import load_stored_values_read_from_memory
from pipelex.kernel.templating_style_ops import resolve_templating_style
from pipelex.language.contract_facts import PatternSearchBudget, charging_pattern_searches_to
from pipelex.pipe_machinery.template_guard_lint import lint_authored_template
from pipelex.pipe_operators.compose.construct_blueprint import ConstructBlueprint
from pipelex.pipe_operators.compose.construct_optional_lint import lint_construct_optional_inputs
from pipelex.pipe_operators.compose.exceptions import PipeComposeError, PipeComposeTemplateError, StructuredContentComposerValueError
from pipelex.pipe_operators.compose.structured_content_composer import StructuredContentComposer
from pipelex.pipe_operators.pipe_operator import PipeOperator
from pipelex.pipe_run.pipe_run_params import PipeRunParams
from pipelex.runtime_hub import get_class_registry
from pipelex.system.job_metadata import JobMetadata
from pipelex.tools.jinja2.exceptions import Jinja2DetectVariablesError
from pipelex.tools.jinja2.jinja2_rendering import locating_template_refusal
from pipelex.tools.jinja2.jinja2_required_variables import detect_jinja2_required_variables, parse_jinja2_read_paths
from pipelex.tools.jinja2.template_category import TemplateCategory
from pipelex.tools.misc.string_utils import get_root_from_dotted_path
from pipelex.tools.templating.templating_style import TemplatingStyle
from pipelex.validation_error_types import PipeValidationErrorType


class PipeComposeOutput(PipeOutput):
    pass


class PipeCompose(PipeOperator[PipeComposeOutput]):
    type: Literal["PipeCompose"] = "PipeCompose"

    # Template mode fields (used when template is provided)
    template: str | None = None
    # The key of the pipe's table holding the template's source, which a refusal its render meets is located on:
    # `template.template` when the template is a table of its own. None in construct mode, whose fields each locate their
    # own refusals (`construct.<path>`), and on a pipe built without its blueprint, whose template is the plain string.
    template_field: str | None = None
    templating_style: TemplatingStyle | None = None
    category: TemplateCategory = Field(default=TemplateCategory.BASIC, strict=False)
    extra_context: dict[str, Any] | None = None

    # Construct mode field (used when construct is provided)
    construct_blueprint: ConstructBlueprint | None = None

    @property
    def template_read_paths(self) -> frozenset[str]:
        """The dotted paths through which the template, or every template field of the construct, reads its inputs.

        Parsed from the sigil-rewritten sources the step renders, each once per template source in a process
        (`parse_jinja2_read_paths`), never on this pipe, which crosses a host boundary inside a pipe job. A step loads
        the stored values these paths read before it renders (`load_stored_values_read_from_memory`), since it renders
        where it runs.

        Raises:
            Jinja2DetectVariablesError: A template does not parse. Nothing is cached then, so each read raises again.
        """
        read_paths: set[str] = set()
        if self.construct_blueprint is not None:
            for _, field_template in self.construct_blueprint.iter_field_templates():
                read_paths.update(
                    parse_jinja2_read_paths(template_category=TemplateCategory.BASIC, template_source=rewrite_template_sigils(field_template))
                )
        elif self.template is not None:
            read_paths.update(parse_jinja2_read_paths(template_category=self.category, template_source=rewrite_template_sigils(self.template)))
        return frozenset(read_paths)

    def _template_read_paths_from_memory(self) -> frozenset[str] | None:
        """The template read paths that read the working memory, None when a template does not parse.

        An `extra_context` key wins over the stuff of the same name in the render (`build_compose_context`), so a path
        starting from one reads the extra context value and nothing of the memory: the stored value under that name is
        never read, and never loaded.
        """
        try:
            read_paths = self.template_read_paths
        except Jinja2DetectVariablesError:
            # The render that follows refuses the template with its own error, located on the template's field.
            return None
        shadowed_names = set(self.extra_context or {})
        return frozenset(read_path for read_path in read_paths if get_root_from_dotted_path(read_path) not in shadowed_names)

    async def _load_stored_values_read_in_step(
        self, *, read_paths: frozenset[str], job_metadata: JobMetadata, working_memory: WorkingMemory, pipe_run_params: PipeRunParams
    ) -> None:
        """Load, through a leaf, the stored values the step reads, so it renders and extracts them over their text.

        The step reads them here, in the operator, which on a host runtime is workflow code that reads no storage.
        Paths reading only inline values dispatch nothing.
        """
        await load_stored_values_read_from_memory(
            memory=working_memory, read_paths=read_paths, job_metadata=job_metadata, cogt_run_params=pipe_run_params.cogt_run_params
        )

    @property
    def is_construct_mode(self) -> bool:
        """Return True if this pipe uses construct mode instead of template mode."""
        return self.construct_blueprint is not None

    @property
    def desc(self) -> str:
        if self.is_construct_mode:
            return f"PipeCompose in construct mode for StructuredContent output of type '{self.output.concept.structure_class_name}'"
        else:
            return f"PipeCompose in template mode with Jinja2 template, templating style {self.templating_style}, category {self.category}"

    @override
    def required_variables(self) -> set[str]:
        if self.construct_blueprint is not None:
            return self.construct_blueprint.get_required_variables()
        else:
            return self._required_variables_for_template()

    def _required_variables_for_template(self) -> set[str]:
        """Get required variables for template mode."""
        if self.template is None:
            return set()

        # `self.template` is authored source (sigils not yet rewritten), so rewrite once before
        # detecting Jinja2 variables — otherwise `$var` / `@var` sigils go unseen as required inputs.
        try:
            full_paths = detect_jinja2_required_variables(
                template_category=self.category,
                template_source=rewrite_template_sigils(self.template),
            )
        except Jinja2DetectVariablesError as exc:
            msg = f"Error detecting required variables for PipeCompose: {exc}"
            raise PipeComposeTemplateError(msg) from exc
        roots: set[str] = set()
        for path in full_paths:
            root = get_root_from_dotted_path(path)
            if not root.startswith("_") and root != "place_holder":
                roots.add(root)
        return roots

    @override
    # TODO: this needs testing!!!
    def needed_inputs(self, *, visited_pipes: set[str] | None = None) -> InputStuffSpecs:
        needed_inputs = InputStuffSpecsFactory.make_empty()
        for input_name, stuff_spec in self.inputs.root.items():
            needed_inputs.add_stuff_spec(
                variable_name=input_name, concept=stuff_spec.concept, multiplicity=stuff_spec.multiplicity, presence=stuff_spec.presence
            )
        return needed_inputs

    @override
    def validate_inputs_static(self):
        # Template lints: no private names, and every reference to a declared-optional input guarded (D7).
        if self.template is not None:
            lint_authored_template(
                pipe_code=self.code,
                domain_code=self.domain_code,
                inputs=self.inputs,
                template_source=self.template,
                template_category=self.category,
                template_label="template",
            )
        # A construct's template fields render too, nested ones included, so the same lints cover them.
        if self.construct_blueprint is not None:
            for path_segments, field_template in self.construct_blueprint.iter_field_templates():
                lint_authored_template(
                    pipe_code=self.code,
                    domain_code=self.domain_code,
                    inputs=self.inputs,
                    template_source=field_template,
                    template_category=TemplateCategory.BASIC,
                    template_label=f"construct field '{'.'.join(path_segments)}'",
                )

    @override
    def validate_inputs_with_library(self):
        pass

    @override
    def validate_output_static(self):
        pass

    @override
    def validate_output_with_library(self):
        # In construct mode, output can be any StructuredContent (not just Text)
        if self.construct_blueprint is not None:
            # A bundle whose concept names an unregistered class is refused when the concept loads, before its pipes are
            # validated, so an output with no structure class here comes from no bundle, and there is nothing to judge.
            structure_class = get_class_registry().get_class(name=self.output.concept.structure_class_name)
            if structure_class is not None:
                lint_construct_optional_inputs(
                    pipe_code=self.code,
                    domain_code=self.domain_code,
                    inputs=self.inputs,
                    output_concept_ref=self.output.concept.concept_ref,
                    construct_blueprint=self.construct_blueprint,
                    structure_class=structure_class,
                )
            return

        # In template mode, output must be Text-compatible or Html-compatible
        concept_library = get_concept_library()
        is_text_compatible = concept_library.is_compatible(
            tested_concept=self.output.concept,
            wanted_concept=get_native_concept(native_concept=NativeConceptCode.TEXT),
            strict=True,
        )
        is_html_compatible = concept_library.is_compatible(
            tested_concept=self.output.concept,
            wanted_concept=get_native_concept(native_concept=NativeConceptCode.HTML),
            strict=True,
        )
        if not (is_text_compatible or is_html_compatible):
            msg = (
                f"The output of a PipeCompose in template mode must be strictly compatible with the Text or Html concept. "
                f"In the pipe '{self.code}' the output is '{self.output.concept.concept_ref}'. "
                "Make sure this concept refines the native Text or Html concept, or use construct mode for StructuredContent."
            )
            raise PipeValidationError(
                message=msg,
                error_type=PipeValidationErrorType.INADEQUATE_OUTPUT_CONCEPT,
                domain_code=self.domain_code,
                pipe_code=self.code,
                provided_concept_code=self.output.concept.concept_ref,
                required_concept_codes=[NativeConceptCode.TEXT.concept_ref, NativeConceptCode.HTML.concept_ref],
            ).with_params(
                declared=self.output.concept.concept_ref,
                expected=[NativeConceptCode.TEXT.concept_ref, NativeConceptCode.HTML.concept_ref],
                pipe_type=self.type,
            )

    @override
    def validate_once_built(self) -> None:
        """Judge the output, whose concept is loaded by then: a step that cannot produce its output is one that cannot be built."""
        self.validate_output_with_library()

    @override
    async def _live_run_operator_pipe(
        self,
        *,
        job_metadata: JobMetadata,
        working_memory: WorkingMemory,
        pipe_run_params: PipeRunParams,
        output_name: str | None = None,
    ) -> PipeComposeOutput:
        if self.is_construct_mode:
            return await self._run_construct_mode(
                job_metadata=job_metadata,
                working_memory=working_memory,
                pipe_run_params=pipe_run_params,
                output_name=output_name,
            )
        else:
            return await self._run_template_mode(
                job_metadata=job_metadata,
                working_memory=working_memory,
                pipe_run_params=pipe_run_params,
                output_name=output_name,
            )

    async def _run_template_mode(
        self,
        *,
        job_metadata: JobMetadata,
        working_memory: WorkingMemory,
        pipe_run_params: PipeRunParams,
        output_name: str | None,
    ) -> PipeComposeOutput:
        """Run PipeCompose in template mode (produces Text or Html output)."""
        if self.template is None:
            # The factory refuses a template mode with no template, so this is a bug of ours.
            msg = "Template is required for template mode"
            raise PipelexUnexpectedError(msg)
        template_read_paths = self._template_read_paths_from_memory()
        if template_read_paths is not None:
            await self._load_stored_values_read_in_step(
                read_paths=template_read_paths, job_metadata=job_metadata, working_memory=working_memory, pipe_run_params=pipe_run_params
            )

        # Resolved here rather than inside the kernel: turning a concept into a class is a library's
        # business, and handing the class over is what spares the kernel a registry read.
        structure_class = get_class_registry().get_required_subclass(
            name=self.output.concept.structure_class_name,
            base_class=StuffContent,
        )
        with locating_template_refusal(template_field=self.template_field or "template"):
            compose_result = await run_compose_template(
                memory=working_memory,
                template=self.template,
                category=self.category,
                concept=self.output.concept,
                output_class=structure_class,
                templating_style=resolve_templating_style(authored=self.templating_style),
                runtime_params=pipe_run_params.params,
                extra_context=self.extra_context,
                result_name=output_name,
            )
        working_memory = compose_result.memory

        # Capture execution data for the graph tracer
        execution_data_dict: dict[str, Any] = {
            "compose_mode": "template",
            "rendered_text": compose_result.rendered_text,
        }
        self._register_execution_data(job_metadata=job_metadata, execution_data=execution_data_dict)

        return PipeComposeOutput(
            working_memory=working_memory,
            pipeline_run_id=job_metadata.run_metadata.pipeline_run_id,
        )

    async def _run_construct_mode(
        self,
        *,
        job_metadata: JobMetadata,
        working_memory: WorkingMemory,
        pipe_run_params: PipeRunParams,
        output_name: str | None,
    ) -> PipeComposeOutput:
        """Run PipeCompose in construct mode (produces StructuredContent output)."""
        if self.construct_blueprint is None:
            # The factory refuses a construct mode with no construct, so this is a bug of ours.
            msg = "Construct blueprint is required for construct mode"
            raise PipelexUnexpectedError(msg)

        # Get the output class from the registry
        output_class = get_class_registry().get_required_subclass(
            name=self.output.concept.structure_class_name,
            base_class=StuffContent,
        )

        # Create composer and compose the structured content
        composer = StructuredContentComposer(
            construct_blueprint=self.construct_blueprint,
            working_memory=working_memory,
            output_class=output_class,
            templating_style=resolve_templating_style(authored=self.templating_style),
            runtime_params=pipe_run_params.params if pipe_run_params else None,
            extra_context=self.extra_context,
            construct_path=f"pipe.{self.code}.construct",
        )
        try:
            # The template fields render and the `from` fields extract here: the stored values they read are loaded first,
            # a `from` field's only when it extracts a value rather than copying the content, which keeps its reference.
            read_paths = set(composer.from_paths_extracting_values())
            template_read_paths = self._template_read_paths_from_memory()
            if template_read_paths is not None:
                read_paths.update(template_read_paths)
            await self._load_stored_values_read_in_step(
                read_paths=frozenset(read_paths), job_metadata=job_metadata, working_memory=working_memory, pipe_run_params=pipe_run_params
            )
            # The pattern searches of the composed structure's fields, nested structures and list items included, share
            # one budget, as an input's do.
            with charging_pattern_searches_to(budget=PatternSearchBudget.for_output()):
                the_content = await composer.compose()
        except PipeComposeError as exc:
            msg = f"In pipe '{self.code}' (output: {self.output.concept.code}): {exc.message}"
            raise PipeComposeError(msg) from exc

        output_stuff = StuffFactory.make_stuff(concept=self.output.concept, content=the_content, name=output_name)

        working_memory.set_new_main_stuff(
            stuff=output_stuff,
            name=output_name,
        )

        execution_data_dict: dict[str, Any] = {
            "compose_mode": "construct",
            "fields": composer.field_resolutions,
        }
        self._register_execution_data(job_metadata=job_metadata, execution_data=execution_data_dict)

        return PipeComposeOutput(
            working_memory=working_memory,
            pipeline_run_id=job_metadata.run_metadata.pipeline_run_id,
        )

    @override
    async def _dry_run_operator_pipe(
        self,
        *,
        job_metadata: JobMetadata,
        working_memory: WorkingMemory,
        pipe_run_params: PipeRunParams,
        output_name: str | None = None,
    ) -> PipeComposeOutput:
        # A dry run's compose builds its output from mock inputs, a rendered text or a constructed object, or a mock of
        # it when the construction fails: one item of the dry run's budget of mock items, spent before it is built.
        spend_dry_run_mock_items(count=1, slot=f"the output of the pipe '{self.code}'")
        if self.is_construct_mode:
            try:
                return await self._live_run_operator_pipe(
                    job_metadata=job_metadata,
                    working_memory=working_memory,
                    pipe_run_params=pipe_run_params,
                    output_name=output_name,
                )
            except PipeComposeError as exc:
                # Construct mode can fail with mock data (e.g., description-only concepts
                # produce empty classes without the fields that dotted paths reference).
                # Only fall back for value errors from the composer (e.g., unresolvable dotted paths),
                # not for type incompatibility or validation errors which are legitimate failures.
                if not isinstance(exc.__cause__, StructuredContentComposerValueError):
                    raise
                # Only swallow the error when running with mock inputs (e.g., graph generation).
                # With real inputs (e.g., pipelex validate), unresolvable paths are real bugs.
                if not get_config().interpreter.pipeline_execution.is_mock_inputs:
                    raise
                return await self._make_mock_construct_output(
                    job_metadata=job_metadata,
                    working_memory=working_memory,
                    output_name=output_name,
                )
        else:
            return await self._live_run_operator_pipe(
                job_metadata=job_metadata,
                working_memory=working_memory,
                pipe_run_params=pipe_run_params,
                output_name=output_name,
            )

    async def _make_mock_construct_output(
        self,
        *,
        job_metadata: JobMetadata,
        working_memory: WorkingMemory,
        output_name: str | None,
    ) -> PipeComposeOutput:
        """Create a mock output for construct mode when composition fails during dry run."""
        output_class = get_class_registry().get_required_subclass(
            name=self.output.concept.structure_class_name,
            base_class=StuffContent,
        )
        # Its one item of the budget was spent when the dry run began (`_dry_run_operator_pipe`).
        # Built off the event loop, in the dry-run mock pool, like every mock build (`dry_run_mock_threads`).
        factory = DryRunFactory.make_dry_run_factory(output_class)
        with scoped_mock_draws(
            pipe_code=self.code,
            dry_run_place=job_metadata.dry_run_place,
            slot="a composed output",
            type_name=self.output.concept.concept_ref,
        ):
            the_content = await run_dry_run_mock_build(DryRunFactory.build_mock, factory=factory)
        output_stuff = StuffFactory.make_stuff(concept=self.output.concept, content=the_content, name=output_name)
        working_memory.set_new_main_stuff(stuff=output_stuff, name=output_name)
        return PipeComposeOutput(
            working_memory=working_memory,
            pipeline_run_id=job_metadata.run_metadata.pipeline_run_id,
        )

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
