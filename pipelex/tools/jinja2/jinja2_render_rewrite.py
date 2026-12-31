"""Rewrite a parsed template so that what no sandbox hook reaches is charged to the render's budget.

These constructs compile to plain Python, with no hook the sandbox could use to charge them:

- iterating a `{% for %}` loop, which an empty loop body makes free, and the nodes of its body that no hook charges
  either (a test on a name, `and`, `or`, `not`, a conditional), which each turn of the loop runs again: every element
  drawn is charged for the number of nodes in the loop's body, and a recursive loop's `loop(children)` charges its
  turns the same;
- running a macro's, a call block's or a block's body, whose nodes the call that runs it does not see: the body starts by
  charging its own nodes;
- joining with `~`;
- comparing (`==`, `<`, `in` and the rest);
- slicing (`value[a:b]`), which bypasses the sandbox's `getitem`;
- writing out a list, a tuple or a dict (`[a, b]`, `(a, b)`, `{k: v}`), which a loop rebuilds, and hashing the dict's keys;
- emitting the template's own static text, which a loop repeats;
- printing a `{% filter %}` block's result, which Jinja writes out without the environment's `finalize`.

`PipelexTemplateEnvironment._generate`, the hook Jinja documents for this, runs the parsed template
through `rewrite_for_render_budget` before compiling it, so that each goes through one of the internal
filters of `jinja2_render_charging.py`. Static text becomes a constant marked safe, which the
environment's `finalize` charges without escaping it. A filter block's result goes through
`printed_block`, which prints it as a `{{ }}` tag prints a value, so a filter returning anything but
text, which Jinja would fail to join into the output, prints through `finalize` too. The rewrite
changes what is charged, and makes such a filter block print, but never changes what a template that
renders without it renders.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from jinja2 import nodes
from jinja2.visitor import NodeTransformer
from typing_extensions import override

from pipelex.tools.jinja2.jinja2_render_charging import (
    BODY_FILTER,
    COMPARE_FILTER,
    COMPARED_FILTER,
    CONCAT_FILTER,
    ITERATE_FILTER,
    KEY_FILTER,
    LITERAL_FILTER,
    PRINTED_BLOCK_FILTER,
    SLICED_FILTER,
)

if TYPE_CHECKING:
    from collections.abc import Callable


def _charging_filter(*, node: nodes.Node, name: str, args: list[nodes.Expr] | None = None) -> nodes.Filter:
    return nodes.Filter(node, name, args or [], [], None, None, lineno=node.lineno)


def _is_charging_filter(*, node: nodes.Node, name: str) -> bool:
    return isinstance(node, nodes.Filter) and node.name == name


def _charged_bound(*, bound: nodes.Expr | None) -> nodes.Expr | None:
    if bound is None or isinstance(bound, nodes.Const) or _is_charging_filter(node=bound, name=KEY_FILTER):
        return bound
    return _charging_filter(node=bound, name=KEY_FILTER)


class _RenderBudgetRewriter(NodeTransformer):
    """Route loops, `~`, comparisons, slices, literals, static text and filter blocks through the budget's internal filters."""

    @override
    def get_visitor(self, node: nodes.Node) -> Callable[..., Any] | None:
        match node:
            case nodes.For():
                return self._rewrite_loop
            case nodes.Macro() | nodes.CallBlock() | nodes.Block():
                return self._rewrite_callable_body
            case nodes.Concat():
                return self._rewrite_concat
            case nodes.Compare():
                return self._rewrite_comparison
            case nodes.Getitem():
                return self._rewrite_item
            case nodes.Filter():
                return self._rewrite_filter
            case nodes.Output():
                return self._rewrite_output
            case nodes.FilterBlock():
                return self._rewrite_filter_block
            case nodes.List() | nodes.Dict():
                return self._rewrite_literal
            case nodes.Pair():
                return self._rewrite_pair
            case nodes.Tuple():
                # A tuple is also what a `for` loop or a `set` unpacks into, which builds nothing.
                return self._rewrite_literal if node.ctx == "load" else None
            case _:
                return None

    def _rewrite_loop(self, node: nodes.For) -> nodes.Node:
        self.generic_visit(node)
        if not _is_charging_filter(node=node.iter, name=ITERATE_FILTER):
            body_nodes = _turn_node_count(loop=node)
            node.iter = _charging_filter(node=node.iter, name=ITERATE_FILTER, args=[nodes.Const(body_nodes, lineno=node.lineno)])
        return node

    def _rewrite_callable_body(self, node: nodes.Macro | nodes.CallBlock | nodes.Block) -> nodes.Node:
        self.generic_visit(node)
        if not (node.body and _is_body_charge(node=node.body[0])):
            body_nodes = _run_node_count(roots=list(node.body))
            charge = _charging_filter(node=nodes.Const(body_nodes, lineno=node.lineno), name=BODY_FILTER)
            # A statement of its own, since what an output prints goes through the caller's `finalize`.
            node.body = [nodes.ExprStmt(charge, lineno=node.lineno), *node.body]
        return node

    def _rewrite_concat(self, node: nodes.Concat) -> nodes.Node:
        self.generic_visit(node)
        return _charging_filter(node=nodes.List(node.nodes, lineno=node.lineno), name=CONCAT_FILTER)

    def _rewrite_comparison(self, node: nodes.Compare) -> nodes.Node:
        self.generic_visit(node)
        if len(node.ops) == 1:
            operand = node.ops[0]
            return _charging_filter(node=node.expr, name=COMPARE_FILTER, args=[nodes.Const(operand.op, lineno=node.lineno), operand.expr])
        # A chained comparison evaluates each operand once and stops at the first false link, so its
        # operands are charged one by one rather than the comparison as a whole.
        sought = _repeated_operand(node=node.expr)
        if not _is_charging_filter(node=node.expr, name=COMPARED_FILTER):
            node.expr = _charging_filter(node=node.expr, name=COMPARED_FILTER)
        for operand in node.ops:
            args: list[nodes.Expr] = []
            if operand.op in {"in", "notin"}:
                args = [nodes.Const(True, lineno=node.lineno), *sought]
            sought = _repeated_operand(node=operand.expr)
            if not _is_charging_filter(node=operand.expr, name=COMPARED_FILTER):
                operand.expr = _charging_filter(node=operand.expr, name=COMPARED_FILTER, args=args)
        return node

    def _rewrite_item(self, node: nodes.Getitem) -> nodes.Node:
        self.generic_visit(node)
        if isinstance(node.arg, nodes.Slice):
            # A dict looks a slice up as a key, which hashes its bounds.
            node.arg.start = _charged_bound(bound=node.arg.start)
            node.arg.stop = _charged_bound(bound=node.arg.stop)
            node.arg.step = _charged_bound(bound=node.arg.step)
            return _charging_filter(node=node, name=SLICED_FILTER)
        return node

    def _rewrite_pair(self, node: nodes.Pair) -> nodes.Node:
        self.generic_visit(node)
        if not isinstance(node.key, nodes.Const) and not _is_charging_filter(node=node.key, name=KEY_FILTER):
            node.key = _charging_filter(node=node.key, name=KEY_FILTER)
        return node

    def _rewrite_literal(self, node: nodes.List | nodes.Tuple | nodes.Dict) -> nodes.Node:
        self.generic_visit(node)
        return _charging_filter(node=node, name=LITERAL_FILTER)

    def _rewrite_filter(self, node: nodes.Filter) -> nodes.Node:
        if (node.name == SLICED_FILTER and isinstance(node.node, nodes.Getitem)) or (
            node.name in {LITERAL_FILTER, CONCAT_FILTER} and isinstance(node.node, (nodes.List, nodes.Tuple, nodes.Dict))
        ):
            # A construct already wrapped: visit what it holds, not the construct again.
            self.generic_visit(node.node)
            node.args = [self.visit(argument) for argument in node.args]
            return node
        self.generic_visit(node)
        return node

    def _rewrite_filter_block(self, node: nodes.FilterBlock) -> nodes.Node:
        self.generic_visit(node)
        if not _is_charging_filter(node=node.filter, name=PRINTED_BLOCK_FILTER):
            # The block's filters apply to its body; the outermost one's result is what the block prints.
            node.filter = _charging_filter(node=node.filter, name=PRINTED_BLOCK_FILTER)
        return node

    def _rewrite_output(self, node: nodes.Output) -> nodes.Node:
        self.generic_visit(node)
        children: list[Any] = []
        for child in node.nodes:
            if isinstance(child, nodes.TemplateData):
                constant = nodes.Const(child.data, lineno=child.lineno)
                children.append(nodes.MarkSafeIfAutoescape(constant, lineno=child.lineno))
            else:
                children.append(child)
        node.nodes = children
        return node


def _repeated_operand(*, node: nodes.Expr) -> list[nodes.Expr]:
    """The operand of a chained comparison again, when evaluating it twice changes nothing and costs nothing: a name or
    a constant.
    """
    match node:
        case nodes.Name():
            return [nodes.Name(node.name, "load", lineno=node.lineno)]
        case nodes.Const():
            return [nodes.Const(node.value, lineno=node.lineno)]
        case _:
            return []


def _is_body_charge(*, node: nodes.Node) -> bool:
    return isinstance(node, nodes.ExprStmt) and _is_charging_filter(node=node.node, name=BODY_FILTER)


def _turn_node_count(*, loop: nodes.For) -> int:
    """The nodes one turn of `loop` runs: its body's and its filter's."""
    roots: list[nodes.Node] = list(loop.body)
    if loop.test is not None:
        roots.append(loop.test)
    return _run_node_count(roots=roots)


def _run_node_count(*, roots: list[nodes.Node]) -> int:
    """The nodes running `roots` runs, each body that runs on its own charge left out: a nested loop's body and
    filter, charged at its own draws, and a macro's, a call block's or a block's body, charged when it runs.
    """
    count = 0
    stack: list[nodes.Node] = list(roots)
    while stack:
        current = stack.pop()
        count += 1
        match current:
            case nodes.For():
                # Its iterable and target run once per turn, and so does its `else`, when it draws nothing.
                stack.extend((current.target, current.iter, *current.else_))
            case nodes.Macro() | nodes.Block():
                pass
            case nodes.CallBlock():
                stack.append(current.call)
            case _:
                stack.extend(current.iter_child_nodes())
    return count


def rewrite_for_render_budget(template: nodes.Template) -> nodes.Template:
    """Rewrite a parsed template in place for the render budget, and return it."""
    rewritten = _RenderBudgetRewriter().visit(template)
    if not isinstance(rewritten, nodes.Template):
        msg = f"Rewriting a template for the render budget returned a '{type(rewritten).__name__}'"
        raise TypeError(msg)
    return rewritten
