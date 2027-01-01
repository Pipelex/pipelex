"""Find the paths whose own value a template prints, as opposed to those it only asks something of.

The document analyzer sends a document held in a field only where the prompt prints the field: a document sent to a
model that the prompt never shows is one nobody asked for. A presence check, a comparison, a count, a loop's iteration
and a filter that makes another value of the field (`claim.annexes|map(attribute='title')`) print no such value. A field
printed through a name the template gives it, by a `set`, a `with` or a macro's argument, is printed. A loop variable is
an item of the list it iterates, so what is printed through one is a path crossing that list, `claims[].form`.

This says nothing of what a path holds, which the analyzer reads from the structure of the input.
"""

from jinja2 import nodes
from jinja2.exceptions import TemplateSyntaxError, UndefinedError

from pipelex.cogt.templating.template_preprocessor import preprocess_template
from pipelex.tools.jinja2.exceptions import Jinja2DetectVariablesError, Jinja2StuffError
from pipelex.tools.jinja2.item_paths import LIST_ITEM_SEGMENT
from pipelex.tools.jinja2.jinja2_environment import make_jinja2_env_without_loader
from pipelex.tools.jinja2.jinja2_parsing import read_jinja2_template
from pipelex.tools.jinja2.jinja2_scopes import ScopeBindings, attribute_chain, resolve_bound_path, walk_template_reads
from pipelex.tools.jinja2.template_category import TemplateCategory


def find_printed_dotted_paths(*, template_source: str, input_names: set[str], template_category: TemplateCategory) -> set[str]:
    """The dotted paths into the inputs whose value the template prints, as `claim.form`, those crossing a list left aside.

    Raises:
        Jinja2DetectVariablesError: The template does not parse.
    """
    return {
        ".".join(segments)
        for segments in find_printed_paths(template_source=template_source, input_names=input_names, template_category=template_category)
        if len(segments) > 1 and LIST_ITEM_SEGMENT not in segments
    }


def find_printed_paths(*, template_source: str, input_names: set[str], template_category: TemplateCategory) -> list[tuple[str, ...]]:
    """The paths into the inputs whose value the template prints, as segments (`("claims", "[]", "form")`), each once, in the
    order they are read.

    Raises:
        Jinja2DetectVariablesError: The template does not parse.
    """
    preprocessed = preprocess_template(template_source, declared_inputs=input_names)
    jinja2_env = make_jinja2_env_without_loader(template_category=template_category)
    try:
        parsed_ast = read_jinja2_template(jinja2_env=jinja2_env, template_source=preprocessed)
    except (Jinja2StuffError, TemplateSyntaxError, UndefinedError) as parse_error:
        msg = f"Jinja2 detect printed paths — the template does not parse: '{parse_error}', template_category: {template_category}"
        raise Jinja2DetectVariablesError(msg) from parse_error
    printed_node_ids = _ids_of_printed_expressions(template=parsed_ast)
    printed_paths: dict[tuple[str, ...], None] = {}

    def collect_printed_path(*, node: nodes.Node, bindings: ScopeBindings) -> bool:
        chain = attribute_chain(node)
        if chain is None:
            return False
        name, attributes = chain
        if id(node) in printed_node_ids:
            # A name the template binds hides the input of that name, and stands for the path it is bound to
            path = resolve_bound_path(name=name, attributes=attributes, bindings=bindings)
            if path is not None and path[0] in input_names:
                printed_paths[path] = None
        return True

    walk_template_reads(template=parsed_ast, global_names=set(jinja2_env.globals), handle_read=collect_printed_path)
    return list(printed_paths)


# The filters that hand a file on, or print its token, rather than make another value of it: `$x` is written with
# `format` and `@x` with `tag`
_FILE_KEEPING_FILTERS = frozenset({"format", "tag", "default", "d"})


def _ids_of_printed_expressions(*, template: nodes.Template) -> set[int]:
    """The nodes whose own value the template prints, directly or through the names it gives it."""
    printed_node_ids: set[int] = set()
    # The printed names whose values are still to be followed
    names_to_follow: list[nodes.Name] = []

    def add_printed(*, expression: nodes.Node | None) -> None:
        if isinstance(expression, nodes.Filter) and expression.name in _FILE_KEEPING_FILTERS:
            add_printed(expression=expression.node)
        elif isinstance(expression, nodes.CondExpr):
            add_printed(expression=expression.expr1)
            add_printed(expression=expression.expr2)
        elif isinstance(expression, nodes.Or):
            add_printed(expression=expression.left)
            add_printed(expression=expression.right)
        elif isinstance(expression, nodes.And):
            # The left side is printed only when it is empty, so it asks whether the value is there
            add_printed(expression=expression.right)
        elif expression is not None:
            printed_node_ids.add(id(expression))
            if isinstance(expression, nodes.Name):
                names_to_follow.append(expression)

    for output_node in template.find_all(nodes.Output):
        for expression in output_node.nodes:
            add_printed(expression=expression)
    # A name may be given the value of another one, so the names are followed until no new one is printed. A value given in
    # a frame reaches the names read in it and in the frames it holds, and no other: a `set` in a loop ends with the loop
    frames_by_node_id = _frames_by_node_id(template=template)
    values_by_binding: dict[tuple[str, int], list[nodes.Node]] = {}
    for name, frame_id, value in _named_values(template=template, frames_by_node_id=frames_by_node_id):
        values_by_binding.setdefault((name, frame_id), []).append(value)
    while names_to_follow:
        printed_name = names_to_follow.pop()
        for frame_id in frames_by_node_id[id(printed_name)]:
            # Taken out once followed, so each value is followed once
            for value in values_by_binding.pop((printed_name.name, frame_id), []):
                add_printed(expression=value)
    return printed_node_ids


# The statements that open a frame of their own: a name bound in one is not bound after it (see `jinja2_scopes`)
_FRAME_NODES = (
    nodes.For,
    nodes.With,
    nodes.Macro,
    nodes.CallBlock,
    nodes.FilterBlock,
    nodes.AssignBlock,
    nodes.Scope,
    nodes.OverlayScope,
    nodes.Block,
)


def _frames_by_node_id(*, template: nodes.Template) -> dict[int, tuple[int, ...]]:
    """The frames each node of the template stands in, from the template's own to the innermost, each by the id of its node."""
    frames_by_node_id: dict[int, tuple[int, ...]] = {}

    def place(*, node: nodes.Node, frames: tuple[int, ...]) -> None:
        frames_by_node_id[id(node)] = frames
        inner_frames = (*frames, id(node)) if isinstance(node, _FRAME_NODES) else frames
        parts_read_outside: list[nodes.Node] = []
        if isinstance(node, nodes.For):
            parts_read_outside = [node.iter]
        elif isinstance(node, nodes.With):
            parts_read_outside = list(node.values)
        elif isinstance(node, nodes.CallBlock):
            parts_read_outside = [node.call]
        outside_ids = {id(part) for part in parts_read_outside}
        for child in node.iter_child_nodes():
            place(node=child, frames=frames if id(child) in outside_ids else inner_frames)

    place(node=template, frames=(id(template),))
    return frames_by_node_id


def _named_values(*, template: nodes.Template, frames_by_node_id: dict[int, tuple[int, ...]]) -> list[tuple[str, int, nodes.Node]]:
    """Each name the template gives a value to, with the frame it is bound in and that value: by a `set`, by a `with`, or as the
    argument of a macro it calls.
    """
    named_values: list[tuple[str, int, nodes.Node]] = []
    for assign_node in template.find_all(nodes.Assign):
        if isinstance(assign_node.target, nodes.Name):
            named_values.append((assign_node.target.name, frames_by_node_id[id(assign_node)][-1], assign_node.node))
    for with_node in template.find_all(nodes.With):
        named_values.extend(
            (target.name, id(with_node), value)
            for target, value in zip(with_node.targets, with_node.values, strict=True)
            if isinstance(target, nodes.Name)
        )
    macros_by_name = {macro_node.name: macro_node for macro_node in template.find_all(nodes.Macro)}
    for call_node in template.find_all(nodes.Call):
        if isinstance(call_node.node, nodes.Name) and call_node.node.name in macros_by_name:
            macro_node = macros_by_name[call_node.node.name]
            # Jinja refuses more arguments than the macro takes when it renders the call
            named_values.extend((argument.name, id(macro_node), value) for argument, value in zip(macro_node.args, call_node.args, strict=False))
            named_values.extend((keyword.key, id(macro_node), keyword.value) for keyword in call_node.kwargs)
    return named_values
