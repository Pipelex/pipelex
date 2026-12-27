"""Find the template variables whose path reaches an `Audio`, which no model reads through a template.

No operator that renders a template for a model presents audio to it in this version of the standard (MTHDS
`mthds-format.md`, "No model listens to audio through a template"): a language model reads text, images and documents,
and a recording reaches it only as a transcript. So a template variable whose path reaches an `Audio`, a single value or
a list, is refused when the bundle loads, and the refusal points to PipeTranscribe. What is refused is the path, not the
root input: `$meeting.recording` is refused, while `$meeting.title` is read as text, and so is a field of the recording
itself that holds text, such as `$recording.title`.

A path is followed through what Jinja lets a template write for it: a loop variable stands for an item of the list it
iterates (`{% for meeting in meetings %}{{ meeting.recording }}` reads `meetings[].recording`), a constant subscript
for the field or the item it names (`meeting["recording"]`, `meetings[0].recording`), and a list field typed
`ListContent[Audio]` for its items. A subscript whose key is computed is not followed past it.

Only a read of the value counts. Asking whether a recording is there, as the test of an `if` or of a conditional
expression (`{% if recording %}`, `recording is defined`, `not recording`), counting a list of recordings
(`recordings|length`), and iterating one into a loop variable, whose own reads are judged through it, render no
recording, so they are not refused: the guard an optional `Audio?` input needs before its title is read stays writable.

Every operator that renders a template for a model refuses through this analysis when its pipe is built. `PipeLLM` calls
`find_audio_variable_paths` on its prompt and on the system prompt it renders, its own or its domain's, and raises its
own factory error, since an inherited system prompt is located on the domain. `PipeImgGen` (its prompt and negative
prompt), `PipeSearch` (its prompt), `PipeJudge` (its prompt and every question) and `PipeSpeechGen` (its text) call
`refuse_audio_reads`, which raises the shared `TemplateReadsUnspokenFileError` located on the template field.

The same walk finds the reads of an `Image` or a `Document` through `find_file_variable_paths`, and `refuse_file_reads`
refuses them as `refuse_audio_reads` refuses a recording, with a finding of the caller's: `PipeSpeechGen` uses it to refuse a
text that would speak one, with the same allowance for a presence check, a count and a loop. The document analyzer uses
it with `is_printed_only`, which counts a field as read only where the template prints it: a refusal errs on the side
of refusing, but a document sent to a model that the prompt never shows is one nobody asked for.
"""

from collections.abc import Callable
from typing import Any

from jinja2 import nodes
from jinja2.exceptions import TemplateSyntaxError, UndefinedError
from pydantic import BaseModel

from pipelex.cogt.templating.template_preprocessor import preprocess_template
from pipelex.core.concepts.annotation_shapes import list_item_annotation, strip_optional
from pipelex.core.concepts.concept import Concept
from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.pipes.variable_multiplicity import parse_concept_with_multiplicity
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.interpreter_hub import get_concept_library, get_native_concept, get_required_concept
from pipelex.pipe_operators.shared.exceptions import TemplateReadsUnspokenFileError
from pipelex.tools.jinja2.exceptions import Jinja2DetectVariablesError, Jinja2StuffError
from pipelex.tools.jinja2.jinja2_environment import make_jinja2_env_without_loader
from pipelex.tools.jinja2.jinja2_parsing import read_jinja2_template
from pipelex.tools.jinja2.jinja2_scopes import LIST_ITEM_SEGMENT, ScopeBindings, attribute_chain, resolve_bound_path, walk_template_reads
from pipelex.tools.jinja2.template_category import TemplateCategory


def find_audio_variable_paths(
    *,
    template_source: str,
    input_specs: dict[str, str],
    domain_code: str,
    template_category: TemplateCategory = TemplateCategory.LLM_PROMPT,
) -> list[str]:
    """The paths of the template's variables that reach an `Audio`, single or a list, in the order they are read.

    Raises:
        Jinja2DetectVariablesError: The template does not parse.
    """
    return find_file_variable_paths(
        template_source=template_source,
        input_specs=input_specs,
        domain_code=domain_code,
        template_category=template_category,
        native_concept_code=NativeConceptCode.AUDIO,
        content_class=AudioContent,
    )


def find_file_variable_paths(
    *,
    template_source: str,
    input_specs: dict[str, str],
    domain_code: str,
    template_category: TemplateCategory,
    native_concept_code: NativeConceptCode,
    content_class: type[StuffContent],
    is_printed_only: bool = False,
) -> list[str]:
    """The paths of the template's variables that reach a file of one native kind, single or a list, in the order they are read.

    The kind is a native file concept and its content class: `Audio` and `AudioContent`, `Image` and `ImageContent`,
    `Document` and `DocumentContent`. A presence check, a count and a loop's iteration are not reads, as the module says.

    Args:
        template_source: The authored template, sigils included.
        input_specs: Each input's concept spec, multiplicity and presence marker included (`{"recordings": "Audio[]"}`).
        domain_code: The domain the inputs' concepts resolve in.
        template_category: The category the template is parsed under.
        native_concept_code: The native concept of the file kind: `Audio`, `Image` or `Document`.
        content_class: The content class a field holding that kind is annotated with, or a subclass of it.
        is_printed_only: Whether to keep only the paths the template prints as they are, leaving out a value that is
            compared, sliced or made into another one by a filter (`search.sources|map(attribute='title')`).

    Returns:
        The paths that reach the kind, each once, as the template writes them (`meeting.recording`, `item.recording`,
        `meetings[0].recording`).

    Raises:
        Jinja2DetectVariablesError: The template does not parse.
    """
    preprocessed = preprocess_template(template_source, declared_inputs=set(input_specs.keys()))
    jinja2_env = make_jinja2_env_without_loader(template_category=template_category)
    try:
        parsed_ast = read_jinja2_template(jinja2_env=jinja2_env, template_source=preprocessed)
    except (Jinja2StuffError, TemplateSyntaxError, UndefinedError) as parse_error:
        msg = f"Jinja2 detect {native_concept_code} paths — the template does not parse: '{parse_error}', template_category: {template_category}"
        raise Jinja2DetectVariablesError(msg) from parse_error
    file_paths: list[str] = []
    unread_node_ids = _ids_of_chains_not_read_as_values(template=parsed_ast)
    printed_node_ids = _ids_of_printed_expressions(template=parsed_ast) if is_printed_only else None

    def collect_file_path(*, node: nodes.Node, bindings: ScopeBindings) -> bool:
        if id(node) in unread_node_ids:
            return True
        if isinstance(node, nodes.Test) and node.name in _PRESENCE_TESTS and _read_chain(node=node.node) is not None:
            # `recording is defined` asks whether the recording is there, and renders none of it
            return True
        if isinstance(node, nodes.Filter) and _is_count_of_chain(node=node):
            # `recordings|length` counts the recordings, and renders none of them
            return True
        if not isinstance(node, (nodes.Name, nodes.Getattr, nodes.Getitem)):
            return False
        chain = _read_chain(node=node)
        if chain is None:
            # A chain that starts from a call or a filter, or whose subscript is computed: its parts are walked into
            return False
        if printed_node_ids is not None and id(node) not in printed_node_ids:
            return True
        name, segments, written = chain
        path = resolve_bound_path(name=name, attributes=segments, bindings=bindings)
        if path is None or path[0] not in input_specs:
            return True
        root_concept = _resolve_concept(concept_spec=input_specs[path[0]], domain_code=domain_code)
        reaches_file = _path_reaches_file(
            segments=path[1:], root_concept=root_concept, native_concept_code=native_concept_code, content_class=content_class
        )
        if reaches_file and written not in file_paths:
            file_paths.append(written)
        return True

    walk_template_reads(template=parsed_ast, global_names=set(jinja2_env.globals), handle_read=collect_file_path)
    return file_paths


_PRESENCE_TESTS = frozenset({"defined", "undefined", "none"})
_COUNT_FILTERS = frozenset({"length", "count"})


def _is_count_of_chain(*, node: nodes.Filter) -> bool:
    """Whether the filter counts what a chain reads, `recordings|length`, with nothing else passed to it."""
    if node.name not in _COUNT_FILTERS or node.node is None:
        return False
    if node.args or node.kwargs or node.dyn_args is not None or node.dyn_kwargs is not None:
        return False
    return _read_chain(node=node.node) is not None


def _ids_of_chains_not_read_as_values(*, template: nodes.Template) -> set[int]:
    """The nodes of chains the template uses without rendering their value.

    A chain standing as the test of an `if` or of a conditional expression, alone or under `not`, `and` and `or`, is
    asked whether it is there. A chain a `for` iterates into a single loop variable is not rendered by the loop: the
    walk binds the variable to the chain's items, and what the body reads from the variable is judged through it.
    """
    unread_node_ids: set[int] = set()

    def add_presence_probes(*, test: nodes.Node) -> None:
        if isinstance(test, (nodes.Name, nodes.Getattr, nodes.Getitem)) and _read_chain(node=test) is not None:
            unread_node_ids.add(id(test))
        elif isinstance(test, nodes.Not):
            add_presence_probes(test=test.node)
        elif isinstance(test, (nodes.And, nodes.Or)):
            add_presence_probes(test=test.left)
            add_presence_probes(test=test.right)

    for if_node in template.find_all(nodes.If):
        add_presence_probes(test=if_node.test)
    for conditional_node in template.find_all(nodes.CondExpr):
        add_presence_probes(test=conditional_node.test)
    for for_node in template.find_all(nodes.For):
        if isinstance(for_node.target, nodes.Name) and attribute_chain(for_node.iter) is not None:
            unread_node_ids.add(id(for_node.iter))
    return unread_node_ids


# The filters that hand a file on, or print its token, rather than make another value of it: `$x` is written with
# `format` and `@x` with `tag`
_FILE_KEEPING_FILTERS = frozenset({"format", "tag", "default", "d"})


def _ids_of_printed_expressions(*, template: nodes.Template) -> set[int]:
    """The nodes whose own value the template prints, directly or through the names it gives it."""
    printed_node_ids: set[int] = set()
    printed_names: set[str] = set()

    def add_printed(*, expression: nodes.Node | None) -> None:
        if isinstance(expression, nodes.Filter) and expression.name in _FILE_KEEPING_FILTERS:
            add_printed(expression=expression.node)
        elif isinstance(expression, nodes.CondExpr):
            add_printed(expression=expression.expr1)
            add_printed(expression=expression.expr2)
        elif isinstance(expression, (nodes.And, nodes.Or)):
            add_printed(expression=expression.left)
            add_printed(expression=expression.right)
        elif expression is not None:
            printed_node_ids.add(id(expression))
            if isinstance(expression, nodes.Name):
                printed_names.add(expression.name)

    for output_node in template.find_all(nodes.Output):
        for expression in output_node.nodes:
            add_printed(expression=expression)
    # A name may be given the value of another one, so the names are followed until no new one is printed
    named_values = _named_values(template=template)
    nb_names_followed = -1
    while nb_names_followed != len(printed_names):
        nb_names_followed = len(printed_names)
        for name, value in named_values:
            if name in printed_names:
                add_printed(expression=value)
    return printed_node_ids


def _named_values(*, template: nodes.Template) -> list[tuple[str, nodes.Node]]:
    """Each name the template gives a value to, with that value: by a `set`, by a `with`, or as the argument of a macro it calls."""
    named_values: list[tuple[str, nodes.Node]] = []
    for assign_node in template.find_all(nodes.Assign):
        if isinstance(assign_node.target, nodes.Name):
            named_values.append((assign_node.target.name, assign_node.node))
    for with_node in template.find_all(nodes.With):
        named_values.extend(
            (target.name, value) for target, value in zip(with_node.targets, with_node.values, strict=True) if isinstance(target, nodes.Name)
        )
    macro_arguments = {macro_node.name: [argument.name for argument in macro_node.args] for macro_node in template.find_all(nodes.Macro)}
    for call_node in template.find_all(nodes.Call):
        if isinstance(call_node.node, nodes.Name) and call_node.node.name in macro_arguments:
            # Jinja refuses more arguments than the macro takes when it renders the call
            named_values.extend(zip(macro_arguments[call_node.node.name], call_node.args, strict=False))
            named_values.extend((keyword.key, keyword.value) for keyword in call_node.kwargs)
    return named_values


def _read_chain(*, node: nodes.Node) -> tuple[str, list[str], str] | None:
    """The name, the segments and the written form of a chain of attributes and constant subscripts.

    A string subscript names a field, as an attribute does; an integer subscript names an item of a list, the
    `[]` segment. Any other shape, a computed subscript, a call or a filter, gives None.
    """
    segments: list[str] = []
    written_parts: list[str] = []
    current = node
    while isinstance(current, (nodes.Getattr, nodes.Getitem)):
        if isinstance(current, nodes.Getattr):
            segments.append(current.attr)
            written_parts.append(f".{current.attr}")
        elif isinstance(current.arg, nodes.Const) and isinstance(current.arg.value, str):
            segments.append(current.arg.value)
            written_parts.append(f".{current.arg.value}")
        elif isinstance(current.arg, nodes.Const) and isinstance(current.arg.value, int):
            segments.append(LIST_ITEM_SEGMENT)
            written_parts.append(f"[{current.arg.value}]")
        else:
            return None
        current = current.node
    if not isinstance(current, nodes.Name):
        return None
    segments.reverse()
    written_parts.reverse()
    return current.name, segments, current.name + "".join(written_parts)


def describe_audio_variable_finding(*, variable_path: str) -> str:
    """The finding of a refusal: it names the variable and points to PipeTranscribe."""
    return (
        f"the variable '{variable_path}' reaches an Audio, which no model reads through a template: "
        "transcribe the recording with a PipeTranscribe and read its Transcript instead"
    )


def refuse_audio_reads(
    *,
    pipe_code: str,
    domain_code: str,
    input_specs: dict[str, str],
    templates: list[tuple[str, str | None]],
    template_category: TemplateCategory,
) -> None:
    """Refuse the first template variable of a pipe whose path reaches an `Audio`, located on the template field reading it.

    Each template is given with the blueprint field that holds it, its key path under the pipe: `prompt`, `question`,
    `questions.<name>.question`, `text`. A template that is absent is skipped, and so is every template of a pipe that
    declares no input, since nothing it reads can then reach an `Audio`.

    Raises:
        TemplateReadsUnspokenFileError: A template reads a variable whose path reaches an `Audio`, `method.schema_violation`.
    """
    refuse_file_reads(
        pipe_code=pipe_code,
        domain_code=domain_code,
        input_specs=input_specs,
        templates=templates,
        template_category=template_category,
        native_concept_code=NativeConceptCode.AUDIO,
        content_class=AudioContent,
        describe_finding=describe_audio_variable_finding,
    )


def refuse_file_reads(
    *,
    pipe_code: str,
    domain_code: str,
    input_specs: dict[str, str],
    templates: list[tuple[str, str | None]],
    template_category: TemplateCategory,
    native_concept_code: NativeConceptCode,
    content_class: type[StuffContent],
    describe_finding: Callable[..., str],
) -> None:
    """Refuse the first template variable of a pipe whose path reaches a file of the kind given, located on its template field.

    The kind is a native file concept and its content class, `Audio` and `AudioContent` for instance, and `describe_finding`
    is called with the keyword `variable_path` to word the refusal, since each kind points to its own remedy. Templates are
    given and skipped as `refuse_audio_reads` says.

    Raises:
        TemplateReadsUnspokenFileError: A template reads a variable whose path reaches such a file, `method.schema_violation`.
    """
    if not input_specs:
        return
    for template_field, template_source in templates:
        if not template_source:
            continue
        file_paths = find_file_variable_paths(
            template_source=template_source,
            input_specs=input_specs,
            domain_code=domain_code,
            template_category=template_category,
            native_concept_code=native_concept_code,
            content_class=content_class,
        )
        if file_paths:
            raise TemplateReadsUnspokenFileError(
                pipe_code=pipe_code,
                domain_code=domain_code,
                template_field=template_field,
                finding=describe_finding(variable_path=file_paths[0]),
            )


def _resolve_concept(*, concept_spec: str, domain_code: str) -> Concept:
    parsed_spec = parse_concept_with_multiplicity(concept_spec)
    domain_and_code = ConceptFactory.make_domain_and_concept_code_from_concept_ref_or_code(
        domain_code=domain_code,
        concept_ref_or_code=parsed_spec.concept_ref_or_code,
    )
    return get_required_concept(
        concept_ref=ConceptFactory.make_concept_ref_with_domain(
            domain_code=domain_and_code.domain_code,
            concept_code=domain_and_code.concept_code,
        ),
    )


def _path_reaches_file(
    *, segments: tuple[str, ...], root_concept: Concept, native_concept_code: NativeConceptCode, content_class: type[StuffContent]
) -> bool:
    # A dynamic concept is compatible with everything, which says nothing about what its value holds: it renders as
    # text, and an author who means a file declares its kind.
    if NativeConceptCode.is_dynamic_concept(concept_code=root_concept.code):
        return False
    concept_library = get_concept_library()
    # Multiplicity does not matter: an item of a list of files is refused as the list is, so the item segments
    # drop out, and a list field's annotation is unwrapped to its item's model below.
    field_names = [segment for segment in segments if segment != LIST_ITEM_SEGMENT]
    if not field_names:
        return concept_library.is_compatible(
            tested_concept=root_concept,
            wanted_concept=get_native_concept(native_concept_code),
            strict=True,
        )
    if not root_concept.declares_a_structure_class:
        # A concept with no structure class, such as Anything, has no fields to follow: a field read from it is no file.
        return False
    annotation: Any = concept_library.get_structure_class(concept=root_concept)
    for field_name in field_names:
        model_class = _model_class_of(annotation=annotation)
        if model_class is None or field_name not in model_class.model_fields:
            return False
        annotation = model_class.model_fields[field_name].annotation
    reached_class = _model_class_of(annotation=annotation)
    return reached_class is not None and issubclass(reached_class, content_class)


def _model_class_of(*, annotation: Any) -> type[BaseModel] | None:
    """The model class an annotation holds, through an `X | None`, a list and a `ListContent`; `None` when it holds no model."""
    inner, _ = strip_optional(annotation=annotation)
    if isinstance(inner, type) and issubclass(inner, ListContent):
        return _model_class_of(annotation=inner.model_fields["items"].annotation)
    if isinstance(inner, type) and issubclass(inner, BaseModel):
        return inner
    if isinstance(inner, type) and issubclass(inner, list):
        return None
    item_annotation = list_item_annotation(annotation=inner)
    if isinstance(item_annotation, type) and issubclass(item_annotation, BaseModel):
        return item_annotation
    return None
