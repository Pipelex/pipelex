from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, Literal, NoReturn
from urllib.parse import urlparse

from mthds.protocol.problem.registry import CoreCode
from pydantic import BaseModel, Field, PrivateAttr
from typing_extensions import override

from pipelex import log
from pipelex.cogt.doc_gen.doc_gen_engine import require_doc_gen_engine_declared, resolve_doc_gen_setting
from pipelex.cogt.doc_gen.doc_gen_format import DocGenFormat, DocGenSource
from pipelex.cogt.doc_gen.doc_gen_setting import DocGenModelChoice, DocGenSetting
from pipelex.cogt.doc_gen.document_composition import (
    BoundTemplateFile,
    ComposedTemplateFile,
    DocumentComposition,
    TemplateInputFile,
    TemplateRenderContext,
    bound_template_name,
    template_input_name,
)
from pipelex.cogt.doc_gen.input_shape import InputShape, ShapeMeter, shape_of_input
from pipelex.cogt.doc_gen.layout_builder import build_layout_document, humanize
from pipelex.cogt.doc_gen.method_file_urls import RelativeUrlBase
from pipelex.cogt.doc_gen.plain_data import plain_data
from pipelex.cogt.doc_gen.sheet_range import SheetRangeFill
from pipelex.cogt.doc_gen.table_fill import CellPolicy, TableFill
from pipelex.cogt.models.model_deck_check import check_doc_gen_choice_with_deck
from pipelex.cogt.templating.template_preprocessor import rewrite_template_sigils
from pipelex.config import get_config
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.method_trees.tree_bundle import MethodFileRef, TreeBundleRef
from pipelex.core.method_trees.tree_file_reads import TreeFileRead, TreeFileUse
from pipelex.core.pipes.exceptions import PipeValidationError
from pipelex.core.pipes.inputs.input_stuff_specs import InputStuffSpecs
from pipelex.core.pipes.pipe_output import PipeOutput
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.interpreter_hub import get_concept_library, get_current_library, get_library_manager, get_native_concept
from pipelex.kernel.compose_ops import build_compose_context
from pipelex.kernel.memory_ops import store_result
from pipelex.kernel.stored_value_ops import load_stored_values_through_leaf
from pipelex.kernel.templating_style_ops import resolve_templating_style
from pipelex.pipe_machinery.template_guard_lint import lint_authored_template
from pipelex.pipe_operators.doc_gen.doc_gen_rendering import render_doc_gen_template
from pipelex.pipe_operators.doc_gen.exceptions import PipeDocGenRunError, PipeDocGenTemplateFileUncheckedError
from pipelex.pipe_operators.doc_gen.table_match_check import RecordLists, joined_texts, record_lists, table_match_fields_refusal
from pipelex.pipe_operators.doc_gen.template_field_check import check_template_field_paths
from pipelex.pipe_operators.doc_gen.template_role_choice import TemplateRoleChoice, choose_template_for_role
from pipelex.pipe_operators.pipe_operator import PipeOperator
from pipelex.pipe_run.pipe_run_params import PipeRunParams
from pipelex.runtime_hub import get_class_registry, get_content_generator
from pipelex.system.job_metadata import JobMetadata
from pipelex.system.work_policy import WorkMeasure, WorkPlace, check_work, is_work_policy_askable
from pipelex.tools.jinja2.jinja2_required_variables import parse_jinja2_read_paths
from pipelex.tools.jinja2.template_category import TemplateCategory
from pipelex.tools.misc.string_utils import get_root_from_dotted_path
from pipelex.tools.storage.storage_file_name import path_safe_file_name
from pipelex.tools.templating.templating_style import TemplatingStyle
from pipelex.tools.uri.resolved_uri import ResolvedBase64DataUrl, ResolvedHttpUrl, ResolvedLocalPath, ResolvedPipelexStorage
from pipelex.tools.uri.uri_resolver import resolve_uri

if TYPE_CHECKING:
    from pipelex.core.stuffs.stuff import Stuff


class PipeDocGenOutput(PipeOutput):
    pass


class PipeDocGen(PipeOperator[PipeDocGenOutput]):
    """Turn the step's inputs into a stored document file, in two stages. It calls no AI model.

    The **compose stage** is pure, and reads no file: it builds the layout tree of the inputs, or renders the inline
    HTML template, or names the template file, a file of the step's method tree, with what the print stage needs to
    use it, and it renders the filename, every template with a strict undefined so a missing field fails rather than
    printing as empty text. The **print stage** is the content generator's `make_rendered_document`, an activity on a
    hosted plane: it reads the template file through the method file store, renders an HTML one with the step's data,
    the step's engine prints the composition, and the bytes are stored through the run's storage provider as a
    `DocumentContent`. The engine is a `doc_gen` model, the one the step names or the model deck's default for its
    format and source, checked when the method loads. A dry run composes for real, which checks the templates against
    mock inputs; its print reads and renders the template file and runs the engine's template checker on an office
    one, and prints and stores nothing.

    A relative URL in an HTML template, such as the `src` of a logo beside it, names a file of the template's method
    tree, resolved against the template file, or against the bundle of an inline template: the composition says where
    the template sits in its tree, and the print stage reads each file the engine asks for from the tree.

    A step with `template_input` takes its office template from one of its inputs: the compose stage names the input's
    document by its URL, the print stage reads it under the run's read scope, and its engine fills a copy, stored as a
    new file, the input's own file being left as it was. The template is unknown when the method loads, so run setup
    checks one the run's caller gives (`pipelex.pipeline.doc_gen_template_inputs`), and the print checks it again before
    it fills it, which covers one an earlier step produced. That input is the template, not data: it is left out of the
    data and of the input shapes the engine fills the template with. `table_fill` says how the template's Tables are
    filled, and an engine that does not declare the fill is refused when the method loads. Under `update`, `match_on` or
    `match_row` says how a record finds its row and `cells` which of its cells may be written, resolved here so the
    engine never picks a default; the load checks that some list of records the step's data holds carries those fields.
    `sheet_range`, under `append` or `update`, names a range on a sheet holding no Table and the list that fills it: the
    load checks that the list is one of records of the step's data, carrying the update's matching fields, and that the
    engine declares the `sheet_range` capability.

    A step naming a `template_role` prints on the office template the run's host bound to that role, when run setup found
    it fit (`pipelex.pipe_operators.doc_gen.template_role_choice`), and otherwise on its own template file or the
    auto-layout, its `source` being that fallback's: the load resolves its engine for both, so a run that binds a file
    never finds the engine unable to fill it. The compose stage names the bound file by its hash for the print stage to
    read, and the step's execution data records the role, the bound file or the fallback taken, and why.
    """

    type: Literal["PipeDocGen"] = "PipeDocGen"
    doc_gen_format: DocGenFormat = Field(strict=False)
    doc_gen_choice: DocGenModelChoice | None = Field(default=None, description="The engine the step names, or None for the deck's default")
    template: str | None = Field(default=None, description="The inline HTML template of a pdf step")
    template_file: str | None = Field(default=None, description="The template file as the method names it")
    template_file_ref: MethodFileRef | None = Field(
        default=None, description="The template file as a file of the step's method tree, which the print stage reads"
    )
    template_bundle_ref: TreeBundleRef | None = Field(
        default=None,
        description=(
            "The bundle of the inline HTML template, as its method tree names it, which the template's relative URLs resolve "
            "against; None when the bundle belongs to no method tree, or the step has no inline template"
        ),
    )
    template_tree_is_one_file: bool = Field(
        default=False,
        description="Whether the inline template's bundle was named alone, so its method tree holds no file beside it",
    )
    template_input: str | None = Field(default=None, description="The input whose file is the office template, when a run supplies it")
    template_role: str | None = Field(
        default=None, description="The template role whose bound file the step prints on when it fits, as the method names it"
    )
    table_fill: TableFill = Field(default=TableFill.REPLACE, strict=False, description="How the template file's Tables are filled")
    match_on: list[str] | None = Field(default=None, description="Under `update`, the fields of the records whose columns are the Table's key")
    match_row: str | None = Field(default=None, description="Under `update`, the field of the records holding the row's position")
    cells: CellPolicy | None = Field(
        default=None, strict=False, description="Under `update`, which cells of a matched row may be written; None under any other fill"
    )
    sheet_range: SheetRangeFill | None = Field(
        default=None, description="Under `append` or `update`, the range on a sheet holding no Table and the list that fills it"
    )
    filename: str | None = None

    # The text of an HTML template file, read when the step was built in a method tree this process holds, for the checks
    # of the method's load: a bundle's, or a crate's whose load validates it where a library holds its tree. None for a
    # step built from a crate by digest alone, which reads no file, and which a validation refuses rather than pass
    # unchecked (`validate_inputs_with_library`).
    _template_file_text: str | None = PrivateAttr(default=None)
    # The images, stylesheets and fonts of its method tree the step's HTML template names by literal relative URLs, by
    # tree path, as the load resolved them when it checked the template in a tree this process holds. Empty for a step
    # built from a crate by digest alone, whose URLs resolve at print, and for a template naming no file.
    _template_asset_tree_paths: list[str] = PrivateAttr(default_factory=list)

    def hold_template_file_text(self, *, template_file_text: str) -> None:
        """Keep the text of the step's HTML template file, read at load, for the load's checks."""
        self._template_file_text = template_file_text
        # The checks made as the pipe was built had no text to read.
        self._is_checked = False

    def hold_template_asset_tree_paths(self, *, asset_tree_paths: list[str]) -> None:
        """Keep the files of the tree the step's HTML template names by literal relative URLs, as the load resolved them."""
        self._template_asset_tree_paths = list(asset_tree_paths)

    @override
    def tree_files_read(self) -> list[TreeFileRead]:
        """The step's template file, then the images, stylesheets and fonts its HTML template names by literal relative URLs.

        A URL the template computes from the run's inputs names a file only once the step prints, so it is not here.
        """
        files_read: list[TreeFileRead] = []
        if self.template_file_ref is not None:
            files_read.append(TreeFileRead(tree_path=self.template_file_ref.tree_path, use=TreeFileUse.TEMPLATE))
        for asset_tree_path in self._template_asset_tree_paths:
            files_read.append(TreeFileRead(tree_path=asset_tree_path, use=TreeFileUse.TEMPLATE_ASSET))
        return files_read

    @property
    def template_file_text(self) -> str | None:
        """The text of the step's HTML template file as the load read and checked it, or None when the load read none."""
        return self._template_file_text

    @property
    def _checked_html_template(self) -> tuple[str, str] | None:
        """The HTML template the load checks, with how a message names it: the inline one, or the file's text when read."""
        if self.template is not None:
            return self.template, "template"
        if self._template_file_text is not None:
            return self._template_file_text, f"template file '{self.template_file}'"
        return None

    @property
    def source(self) -> DocGenSource:
        """What the step composes from with what its method holds: for a step naming a role, the fallback's source."""
        has_template = self.template is not None or self.template_file is not None or self.template_input is not None
        return DocGenSource.for_step(doc_gen_format=self.doc_gen_format, has_template=has_template)

    @property
    def possible_sources(self) -> list[DocGenSource]:
        """Every source the step may compose from in a run: its own, and a template file when a run binds one to its role."""
        sources = [self.source]
        if self.template_role is not None and DocGenSource.TEMPLATE_FILE not in sources:
            sources.append(DocGenSource.TEMPLATE_FILE)
        return sources

    @override
    def needed_inputs(self, *, visited_pipes: set[str] | None = None) -> InputStuffSpecs:
        return self.inputs

    @override
    def required_variables(self) -> set[str]:
        roots: set[str] = set()
        checked_html_template = self._checked_html_template
        html_template = checked_html_template[0] if checked_html_template is not None else None
        for template_source, category in ((html_template, TemplateCategory.HTML), (self.filename, TemplateCategory.BASIC)):
            if template_source is None:
                continue
            for path in parse_jinja2_read_paths(template_category=category, template_source=rewrite_template_sigils(template_source)):
                root = get_root_from_dotted_path(path)
                if not root.startswith("_") and root != "place_holder":
                    roots.add(root)
        return roots

    def resolve_engine(self, *, source: DocGenSource | None = None) -> DocGenSetting:
        """The engine this step prints on from `source`, its own by default, resolved in the model deck and checked here."""
        return resolve_doc_gen_setting(
            doc_gen_choice=self.doc_gen_choice,
            doc_gen_format=self.doc_gen_format,
            source=source or self.source,
            pipe_code=self.code,
            table_fill=self.table_fill,
            fills_sheet_range=self.sheet_range is not None,
        )

    @override
    def validate_inputs_static(self):
        # The engine is resolved when the method loads, so a step no engine here prints is refused before a run spends anything.
        if self.doc_gen_choice is not None:
            with self.locating_model_choice(field_name="model"):
                # The built-in engine or one of the plugin's, named where this installation does not declare it, is refused
                # naming its remedy before the deck check would call it an unknown model.
                require_doc_gen_engine_declared(
                    doc_gen_choice=self.doc_gen_choice, doc_gen_format=self.doc_gen_format, source=self.source, pipe_code=self.code
                )
                check_doc_gen_choice_with_deck(doc_gen_choice=self.doc_gen_choice)
        # A step naming a role prints from a template file in a run that binds one, so its engine must print from both.
        for source in self.possible_sources:
            self.resolve_engine(source=source)

        # The same template lints as PipeCompose: no private names, and every reference to a declared-optional input
        # guarded. The filename gets both too, since it renders as strictly as the template does.
        checked_html_template = self._checked_html_template
        if checked_html_template is not None:
            html_template, html_template_label = checked_html_template
            lint_authored_template(
                pipe_code=self.code,
                domain_code=self.domain_code,
                inputs=self.inputs,
                template_source=html_template,
                template_category=TemplateCategory.HTML,
                template_label=html_template_label,
            )
        if self.filename is not None:
            lint_authored_template(
                pipe_code=self.code,
                domain_code=self.domain_code,
                inputs=self.inputs,
                template_source=self.filename,
                template_category=TemplateCategory.BASIC,
                template_label="filename",
            )

    @override
    def validate_inputs_with_library(self):
        # The template input's file is filled as the step's template, so its concept must be a document.
        if self.template_input is not None:
            self._validate_template_input_concept(template_input=self.template_input)
        # A sheet range's list is a list of records of the step's data, which an update matches to rows by its fields.
        if self.sheet_range is not None:
            self._validate_sheet_range_list(sheet_range=self.sheet_range)
        # An update matches each record to its row by fields some list of records of the step's data must carry.
        elif self.table_fill.is_update:
            self._validate_table_match_fields()
        # A step built from a crate by digest alone holds no text of its HTML template file, so no check of it ran: the
        # validation refuses rather than reach a verdict the template could contradict. A load that skips validation,
        # such as a worker's load of the crate a validated library made, never gets here.
        if self.template_file is not None and self.doc_gen_format.is_template_html and self._template_file_text is None:
            msg = (
                f"PipeDocGen '{self.code}' prints from the HTML template file '{self.template_file}', which this validation "
                "cannot check: the step was built from a library crate, which names its method tree by digest and carries "
                "none of its files, and no library of this process holds that tree. Validate the method where its files are."
            )
            raise PipeDocGenTemplateFileUncheckedError(msg)
        # Every field a template reads exists on its input's concept, which is known once the library is loaded.
        checked_html_template = self._checked_html_template
        if checked_html_template is not None:
            html_template, html_template_label = checked_html_template
            check_template_field_paths(
                pipe_code=self.code,
                template_source=html_template,
                template_category=TemplateCategory.HTML,
                label=html_template_label,
                inputs=self.inputs,
            )
        if self.filename is not None:
            check_template_field_paths(
                pipe_code=self.code,
                template_source=self.filename,
                template_category=TemplateCategory.BASIC,
                label="filename",
                inputs=self.inputs,
            )

    def _validate_template_input_concept(self, *, template_input: str) -> None:
        """Refuse a template input whose concept does not refine `Document`, since its file is the template filled."""
        stuff_spec = self.inputs.root[template_input]
        document_concept = get_native_concept(native_concept=NativeConceptCode.DOCUMENT)
        if get_concept_library().is_compatible(tested_concept=stuff_spec.concept, wanted_concept=document_concept, strict=True):
            return
        msg = (
            f"PipeDocGen '{self.code}' takes its template from the input '{template_input}', declared as "
            f"'{stuff_spec.concept.concept_ref}', which is not a Document. Declare it as {document_concept.concept_ref}, "
            "or as a concept that refines it."
        )
        raise (
            PipeValidationError(message=msg, domain_code=self.domain_code, pipe_code=self.code)
            .with_error_code(CoreCode.METHOD_INPUT_CONCEPT_MISMATCH)
            .with_params(input=template_input, declared=stuff_spec.concept.concept_ref, expected=[document_concept.concept_ref])
        )

    def _validate_table_match_fields(self) -> None:
        """Refuse an update whose `match_on` or `match_row` no list of records of the step's data carries.

        Which list fills which Table is known only once the template is read, so the step is refused only when no list
        of records carries every field the update matches by, since then no Table could be updated; a list lacking them,
        such as a list of notes beside the list of line items, fills no Table, or else the engine refuses its fill. Each
        list that carries the fields is held to their kinds. A step whose data holds no list of records at all has nothing
        to update a Table's rows with, unless some value's shape is undeclared, such as a JSON input, which may hold one
        this check cannot see.

        Raises:
            PipeValidationError: No list of records carries every field, or a list that does holds one of a kind that
                cannot match a row, or the step's data holds no list of records.
            WorkRefusedError: The work policy refuses the text naming the step's lists.
        """
        refusal = table_match_fields_refusal(found=record_lists(input_shapes=self.input_shapes()), match_on=self.match_on, match_row=self.match_row)
        if refusal is not None:
            field_name, finding = refusal
            self._refuse_table_match(field_name=field_name, finding=finding)

    def _validate_sheet_range_list(self, *, sheet_range: SheetRangeFill) -> None:
        """Refuse a sheet range whose `list` names no list of records of the step's data, or, under an update, one lacking its matching fields.

        A value whose shape is undeclared, such as a JSON input, may hold the list unseen, so a path under one passes.

        Raises:
            PipeValidationError: The list is not one of records of the step's data, or, under an update, its records
                lack a field the update matches rows by, or hold one of a kind that cannot match.
            WorkRefusedError: The work policy refuses the text naming the step's lists.
        """
        found = record_lists(input_shapes=self.input_shapes())
        named_list = next((record_list for record_list in found.lists if record_list.path.is_written_as(text=sheet_range.list)), None)
        if named_list is None:
            if any(path.leads_to(text=sheet_range.list) for path in found.undeclared_paths):
                return
            available = joined_texts(texts=(f"'{record_list.path.written()}'" for record_list in found.lists), separator=", ") or "none"
            self._refuse_table_match(
                field_name="sheet_range",
                finding=(
                    f"'sheet_range' fills its range from the list '{sheet_range.list}', which is no list of records of the step's "
                    f"data (its lists of records: {available})"
                ),
            )
        if not self.table_fill.is_update:
            return
        refusal = table_match_fields_refusal(
            found=RecordLists(lists=[named_list], undeclared_paths=[]), match_on=self.match_on, match_row=self.match_row
        )
        if refusal is not None:
            field_name, finding = refusal
            self._refuse_table_match(field_name=field_name, finding=finding)

    def _refuse_table_match(self, *, field_name: str, finding: str) -> NoReturn:
        """Refuse the step's `match_on`, `match_row` or `sheet_range`, located at the field's key path."""
        msg = f"PipeDocGen '{self.code}': {finding}."
        raise PipeValidationError(
            message=msg,
            domain_code=self.domain_code,
            pipe_code=self.code,
            field_name=field_name,
        ).with_params(field_path=f"pipe.{self.code}.{field_name}", finding=finding)

    @override
    def validate_output_static(self):
        pass

    @override
    def validate_output_with_library(self):
        pass

    ####################################################################################################################
    # Compose stage
    ####################################################################################################################

    def _named_contents(self, working_memory: WorkingMemory) -> list[tuple[str, StuffContent]]:
        """The declared inputs present in memory, in declared order; an absent optional input is skipped.

        The template input is the step's template, not data it fills the template with, so it is left out.
        """
        named_contents: list[tuple[str, StuffContent]] = []
        for input_name in self.inputs.variables:
            if input_name == self.template_input:
                continue
            stuff = working_memory.get_optional_stuff(input_name)
            if stuff is not None:
                named_contents.append((input_name, stuff.content))
        return named_contents

    def _title(self, named_contents: list[tuple[str, StuffContent]]) -> str:
        """The document's title: its one input's name, or the step's code when it has several."""
        if len(named_contents) == 1:
            return humanize(named_contents[0][0])
        return humanize(self.code)

    async def _render(
        self,
        *,
        template: str,
        category: TemplateCategory,
        context: dict[str, Any],
        label: str,
        template_field: str,
        templating_style: TemplatingStyle | None = None,
    ) -> str:
        return await render_doc_gen_template(
            pipe_code=self.code,
            template=template,
            category=category,
            context=context,
            label=label,
            template_field=template_field,
            templating_style=templating_style,
        )

    async def compose(
        self, *, working_memory: WorkingMemory, pipe_run_params: PipeRunParams, bound_template: BoundTemplateFile | None = None
    ) -> DocumentComposition:
        """The pure half of the step: everything the print stage needs, and nothing printed yet.

        It reads no file, so it runs where the step runs, in a workflow on a hosted plane. An inline HTML template is
        rendered here, its text being the bundle's own; a template file is named by its tree's digest and its tree path,
        for the print stage to read it: an HTML one with the step's data and the run's crate, which the print stage
        renders it with, an office one with the step's data as plain data and the shapes of its inputs. A file bound to
        the step's role, `bound_template`, is named by its hash, and printed in place of the step's own template.
        """
        context = build_compose_context(memory=working_memory, runtime_params=pipe_run_params.params)
        template_input_file = self._template_input_file(working_memory=working_memory) if self.template_input is not None else None
        # Without a filename, the output is named after the step, or after the template input's file, which it is a copy of.
        rendered_filename = (template_input_file.filename if template_input_file is not None else None) or self.code
        if self.filename is not None:
            # A `$name` sigil in the filename expands to the `format` filter, which prints under the render's templating style.
            rendered_filename = await self._render(
                template=self.filename,
                category=TemplateCategory.BASIC,
                context=context,
                label="filename",
                template_field="filename",
                templating_style=resolve_templating_style(authored=None),
            )
        # Stored under a name every `pipelex-storage://` reader serves, the hosted platform's included.
        filename = path_safe_file_name(name=rendered_filename, fallback=self.code, extension=self.doc_gen_format.suffix)
        named_contents = self._named_contents(working_memory)
        title = self._title(named_contents)
        source = DocGenSource.TEMPLATE_FILE if bound_template is not None else self.source
        match source:
            case DocGenSource.LAYOUT:
                return DocumentComposition(
                    format=self.doc_gen_format,
                    source=source,
                    filename=filename,
                    title=title,
                    layout=build_layout_document(title=title, named_contents=named_contents),
                )
            case DocGenSource.HTML:
                if self.template is not None:
                    html = await self._render(
                        template=self.template,
                        category=TemplateCategory.HTML,
                        context=context,
                        label="template",
                        template_field="template",
                        templating_style=resolve_templating_style(authored=None),
                    )
                    return DocumentComposition(
                        format=self.doc_gen_format,
                        source=source,
                        filename=filename,
                        title=title,
                        html=html,
                        url_base=self._inline_template_url_base(),
                    )
                html_template_file = self._composed_template_file(
                    render_context=self._render_context(working_memory=working_memory, pipe_run_params=pipe_run_params)
                )
                html_file_ref = self._required_template_file_ref()
                return DocumentComposition(
                    format=self.doc_gen_format,
                    source=source,
                    filename=filename,
                    title=title,
                    template_file=html_template_file,
                    url_base=RelativeUrlBase(
                        tree_digest=html_file_ref.tree_digest,
                        holder=html_file_ref.tree_path,
                        template_label=f"the template file '{html_file_ref.tree_path}'",
                    ),
                )
            case DocGenSource.TEMPLATE_FILE:
                template_file: ComposedTemplateFile
                if bound_template is not None:
                    template_file = ComposedTemplateFile(
                        file=bound_template,
                        name=bound_template_name(role=bound_template.role),
                        pipe_ref=self.pipe_ref,
                        input_shapes=self.input_shapes(),
                    )
                elif template_input_file is not None:
                    template_file = ComposedTemplateFile(
                        file=template_input_file,
                        name=template_input_name(input_name=template_input_file.input_name),
                        pipe_ref=self.pipe_ref,
                        input_shapes=self.input_shapes(),
                    )
                else:
                    template_file = self._composed_template_file(input_shapes=self.input_shapes())
                return DocumentComposition(
                    format=self.doc_gen_format,
                    source=source,
                    filename=filename,
                    title=title,
                    template_file=template_file,
                    data={name: plain_data(content) for name, content in named_contents},
                    table_fill=self.table_fill,
                    match_on=self.match_on,
                    match_row=self.match_row,
                    cells=self.cells,
                    sheet_range=self.sheet_range,
                )

    def _inline_template_url_base(self) -> RelativeUrlBase | None:
        """Where the inline template's relative URLs resolve: against its bundle, in the bundle's method tree, when it has one."""
        bundle_ref = self.template_bundle_ref
        if bundle_ref is None:
            return None
        if bundle_ref.tree_path is None:
            template_label = f"the inline template of PipeDocGen '{self.code}', in bundles loaded from content strings"
        else:
            template_label = f"the inline template of PipeDocGen '{self.code}', in '{bundle_ref.tree_path}'"
        return RelativeUrlBase(
            tree_digest=bundle_ref.tree_digest,
            holder=bundle_ref.tree_path,
            template_label=template_label,
            is_one_file_tree=self.template_tree_is_one_file,
        )

    def _composed_template_file(
        self, *, render_context: TemplateRenderContext | None = None, input_shapes: dict[str, InputShape] | None = None
    ) -> ComposedTemplateFile:
        """The step's template file as its print stage reads it.

        Raises:
            PipeDocGenRunError: The step names no template file in its method tree.
        """
        if self.template_file is None:
            msg = f"PipeDocGen '{self.code}' prints from a template file but names none in its method tree."
            raise PipeDocGenRunError(msg).with_error_code(CoreCode.RUNTIME_UNEXPECTED)
        return ComposedTemplateFile(
            file=self._required_template_file_ref(),
            name=self.template_file,
            pipe_ref=self.pipe_ref,
            render_context=render_context,
            input_shapes=input_shapes or {},
        )

    def _required_template_file_ref(self) -> MethodFileRef:
        """The step's template file in its method tree.

        Raises:
            PipeDocGenRunError: The step names no template file in its method tree.
        """
        if self.template_file_ref is None:
            msg = f"PipeDocGen '{self.code}' prints from a template file but names none in its method tree."
            raise PipeDocGenRunError(msg).with_error_code(CoreCode.RUNTIME_UNEXPECTED)
        return self.template_file_ref

    def _template_input_file(self, *, working_memory: WorkingMemory) -> TemplateInputFile:
        """The document of the step's template input, named by its URL for the print stage to read.

        Raises:
            PipeDocGenRunError: The template input is absent from memory, or does not hold a document.
        """
        template_input = self.template_input
        stuff = working_memory.get_optional_stuff(template_input) if template_input is not None else None
        if template_input is None or stuff is None:
            msg = f"PipeDocGen '{self.code}' takes its template from the input '{template_input}', which is not in its working memory."
            raise PipeDocGenRunError(msg).with_error_code(CoreCode.RUNTIME_UNEXPECTED)
        document = stuff.content
        if not isinstance(document, DocumentContent):
            msg = f"PipeDocGen '{self.code}' takes its template from the input '{template_input}', which holds no document."
            raise PipeDocGenRunError(msg).with_error_code(CoreCode.RUNTIME_UNEXPECTED)
        return TemplateInputFile(
            input_name=template_input,
            url=document.url,
            mime_type=document.mime_type,
            filename=_document_file_name(document=document),
        )

    def _render_context(self, *, working_memory: WorkingMemory, pipe_run_params: PipeRunParams) -> TemplateRenderContext:
        """What the print stage renders the step's HTML template file with, wherever it runs.

        Only the stuffs the step's inputs name travel, under those names: the load checked that the template reads no other
        variable but the run's params. The run's crate travels as its concepts and domains alone, which type them.

        Raises:
            PipeDocGenRunError: The library the step runs in has no crate.
        """
        library_id = get_current_library()
        crate = get_library_manager().get_crate(library_id=library_id)
        if crate is None:
            msg = f"PipeDocGen '{self.code}' cannot name its template file's data: the library it runs in has no crate."
            raise PipeDocGenRunError(msg).with_error_code(CoreCode.RUNTIME_UNEXPECTED)
        input_stuffs: dict[str, Stuff] = {}
        for input_name in self.inputs.variables:
            stuff = working_memory.get_optional_stuff(input_name)
            if stuff is not None:
                input_stuffs[input_name] = stuff
        return TemplateRenderContext(
            crate_fingerprint=crate.fingerprint,
            concepts_crate=crate.concepts_only().model_dump(mode="json"),
            working_memory_raw=WorkingMemory(root=input_stuffs).dump_for_transport(),
            runtime_params=dict(pipe_run_params.params),
        )

    def input_shapes(self) -> dict[str, InputShape]:
        """The step's declared inputs by name, as the shape of their plain data, which an office template is checked against.

        The template input is the template itself, not data filled into it, so it is left out. Inputs of one class share
        its shape, though whoever writes the shapes out writes it for each of them.

        Raises:
            WorkRefusedError: The work policy refuses what the shapes hold together, asked as each input is described.
        """
        shapes: dict[str, InputShape] = {}
        described: dict[type[BaseModel], InputShape] = {}
        is_askable = is_work_policy_askable()
        meter = ShapeMeter()
        nodes = 0
        characters = 0
        for input_name, stuff_spec in self.inputs.root.items():
            if input_name == self.template_input:
                continue
            content_class: type[StuffContent] | None = None
            if stuff_spec.concept.declares_a_structure_class:
                content_class = get_class_registry().get_required_subclass(name=stuff_spec.concept.structure_class_name, base_class=StuffContent)
            shapes[input_name] = shape_of_input(
                content_class=content_class,
                is_list=stuff_spec.is_multiple(),
                node_budget=get_config().interpreter.method_limits.max_shape_description_nodes,
                described=described,
            )
            if is_askable:
                input_size = meter.size_of(shape=shapes[input_name])
                nodes += input_size.nodes
                characters += len(input_name) + input_size.characters
                check_work(place=WorkPlace.INPUT_SHAPES, amounts={WorkMeasure.ITEMS: nodes, WorkMeasure.CHARACTERS: characters})
        return shapes

    ####################################################################################################################
    # Runs
    ####################################################################################################################

    async def _load_stored_inputs(self, *, job_metadata: JobMetadata, working_memory: WorkingMemory, pipe_run_params: PipeRunParams) -> None:
        """Load the stored values of the step's inputs that the compose stage reads, through the content generator's leaf.

        The compose stage reads the inputs synchronously, in the step, which on a hosted plane is workflow code: the layout
        reads every input whole, an inline HTML template and the filename render over them, and an office template's
        plain data is every input's value. An HTML template file is rendered by the print stage, which loads what it
        renders itself (`DocGenTemplateFileStage`), so without a filename nothing is loaded here for it.

        Raises:
            UriReadRefusedError: A stored value's URL is outside the run's read scope.
            StoredValueUnreadableError: A stored text is not a value of its content's kind.
        """
        if self.source.is_html and self.template is None and self.filename is None:
            return
        await load_stored_values_through_leaf(
            roots=dict(self._named_contents(working_memory)),
            read_paths=None,
            job_metadata=job_metadata,
            cogt_run_params=pipe_run_params.cogt_run_params,
        )

    def _store_document(
        self,
        *,
        job_metadata: JobMetadata,
        working_memory: WorkingMemory,
        document: DocumentContent,
        doc_gen_setting: DocGenSetting,
        output_name: str | None,
        source: DocGenSource,
        template_role_choice: TemplateRoleChoice | None,
    ) -> PipeDocGenOutput:
        # The output concept refines Document, so its class is DocumentContent or a subclass of it.
        output_class = get_class_registry().get_required_subclass(name=self.output.concept.structure_class_name, base_class=DocumentContent)
        content = output_class.model_validate(document.model_dump())
        working_memory = store_result(memory=working_memory, concept=self.output.concept, content=content, result_name=output_name)
        self._register_execution_data(
            job_metadata=job_metadata,
            execution_data={
                "format": self.doc_gen_format,
                # What the step printed from in this run: a template file when it printed on a file bound to its role.
                "source": source,
                "template_input": self.template_input,
                # The role the step names, the bound file it printed on or the fallback it took, and why.
                "template_role": template_role_choice.model_dump(mode="json") if template_role_choice is not None else None,
                "table_fill": self.table_fill,
                "match_on": self.match_on,
                "match_row": self.match_row,
                "cells": self.cells,
                "sheet_range": self.sheet_range.model_dump() if self.sheet_range is not None else None,
                "resolved_model": doc_gen_setting.model,
                "filename": document.filename,
                "url": document.url,
            },
        )
        return PipeDocGenOutput(working_memory=working_memory, pipeline_run_id=job_metadata.run_metadata.pipeline_run_id)

    @override
    async def _live_run_operator_pipe(
        self,
        *,
        job_metadata: JobMetadata,
        working_memory: WorkingMemory,
        pipe_run_params: PipeRunParams,
        output_name: str | None = None,
    ) -> PipeDocGenOutput:
        await self._load_stored_inputs(job_metadata=job_metadata, working_memory=working_memory, pipe_run_params=pipe_run_params)
        template_role_choice = self._template_role_choice(job_metadata=job_metadata)
        composition = await self.compose(
            working_memory=working_memory,
            pipe_run_params=pipe_run_params,
            bound_template=template_role_choice.bound_template() if template_role_choice is not None else None,
        )
        doc_gen_setting = self.resolve_engine(source=composition.source)
        document = await get_content_generator().make_rendered_document(
            job_metadata=job_metadata,
            cogt_run_params=pipe_run_params.cogt_run_params,
            composition=composition,
            doc_gen_setting=doc_gen_setting,
        )
        log.verbose(f"PipeDocGen '{self.code}' stored {document.filename} at {document.url}")
        return self._store_document(
            job_metadata=job_metadata,
            working_memory=working_memory,
            document=document,
            doc_gen_setting=doc_gen_setting,
            output_name=output_name,
            source=composition.source,
            template_role_choice=template_role_choice,
        )

    def _template_role_choice(self, *, job_metadata: JobMetadata) -> TemplateRoleChoice | None:
        """The template the step prints on for the role it names, from the run's bindings and setup's checks; None with no role."""
        if self.template_role is None:
            return None
        return choose_template_for_role(
            role=self.template_role,
            doc_gen_format=self.doc_gen_format,
            pipe_ref=self.pipe_ref,
            has_template_file=self.template_file is not None,
            run_metadata=job_metadata.run_metadata,
        )

    @override
    async def _dry_run_operator_pipe(
        self,
        *,
        job_metadata: JobMetadata,
        working_memory: WorkingMemory,
        pipe_run_params: PipeRunParams,
        output_name: str | None = None,
    ) -> PipeDocGenOutput:
        # The live path with the dry mode riding into the leaf: the compose stage runs for real against the mock
        # inputs, which checks the inline templates, and the leaf reads and checks the template file, rendering an HTML
        # one and handing an office one to its engine's checker, and prints and stores nothing.
        return await self._live_run_operator_pipe(
            job_metadata=job_metadata,
            working_memory=working_memory,
            pipe_run_params=pipe_run_params,
            output_name=output_name,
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


def _document_file_name(*, document: DocumentContent) -> str | None:
    """The file name of a document: the one it carries, or the last segment of its URL's path, None for a data URL."""
    if document.filename:
        return document.filename
    resolved = resolve_uri(document.url)
    path: str
    match resolved:
        case ResolvedPipelexStorage():
            path = resolved.storage_uri
        case ResolvedHttpUrl():
            path = urlparse(resolved.url).path
        case ResolvedLocalPath():
            path = resolved.path
        case ResolvedBase64DataUrl():
            return None
    return PurePosixPath(path).name or None
