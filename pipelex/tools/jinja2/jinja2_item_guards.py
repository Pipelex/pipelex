"""Guard classification for the items of a list that may hold gaps, an input declared `X?[]`.

A gap stands in the place of a missing item and has no field, so a template that reads a field of an item must first tell a
value from a gap, which is false: `{% if item %}`, an inline conditional, a loop that passes over the gaps
(`{% for item in items if item %}`) or the filter `select`, which keeps the items that exist. This module finds the reads no
guard covers, and validation refuses them. The standard defines the rule in "Lists With Gaps in Templates".

The walk follows values rather than names: it knows which expressions hold the list, a list of such lists, or one item that
may be a gap, through loops, `set`, `with`, positions, slices and the filters that keep the items as they are. It follows
nothing it cannot be sure of, such as a macro's argument or an attribute of a `namespace`: the render refuses a read of a
gap's field that this walk did not see.
"""

from collections.abc import Generator
from contextlib import contextmanager
from typing import Any, NamedTuple

from jinja2 import nodes
from jinja2.exceptions import TemplateSyntaxError
from pydantic.dataclasses import dataclass

from pipelex.tools.jinja2.exceptions import Jinja2DetectVariablesError
from pipelex.tools.jinja2.jinja2_environment import make_jinja2_env_without_loader
from pipelex.tools.jinja2.jinja2_parsing import read_jinja2_template
from pipelex.tools.jinja2.jinja2_scopes import frame_bound_names
from pipelex.tools.jinja2.template_category import TemplateCategory

# The attributes of a list input that give the list itself.
_LIST_ATTRIBUTES = frozenset({"items", "_content"})
# The filters giving a list of the same items, in another order or fewer of them.
_ITEM_KEEPING_FILTERS = frozenset({"list", "reverse", "sort", "unique", "reject", "select"})
# The filters giving a list of lists of the same items.
_GROUPING_FILTERS = frozenset({"batch", "slice"})
# The filters giving one of the items.
_ONE_ITEM_FILTERS = frozenset({"first", "last", "random", "min", "max"})
# The filters reading a field of each item, by the place of the argument that names it, also given as `attribute=`.
_FIELD_ARGUMENT_PLACES = {
    "groupby": 0,
    "selectattr": 0,
    "rejectattr": 0,
    "sum": 0,
    "join": 1,
    "unique": 1,
    "min": 1,
    "max": 1,
    "sort": 2,
}
_DEFAULT_FILTERS = frozenset({"default", "d"})
_NEIGHBOUR_ATTRIBUTES = frozenset({"previtem", "nextitem"})


@dataclass(frozen=True)
class UnguardedItemRead:
    """One read of a field of an item that may be missing, with no guard over it.

    `item` is the item as the template writes it, `None` when a filter reads the field of every item of a list.
    """

    variable_name: str
    path: str
    item: str | None

    @property
    def remedy(self) -> str:
        """The guard to write, as a sentence."""
        if self.item is None:
            return "Keep the items that exist with the filter `select`, before the one reading the field."
        return (
            f"Read it only when the item exists, in `{{% if {self.item} %}}...{{% endif %}}` or with `... if {self.item} else ...`, "
            "or keep the items that exist with the filter `select`."
        )


class _Held(NamedTuple):
    """What an expression holds of a list with gaps."""

    variable_name: str
    # How many lists stand around the items: 0 for one item, 1 for the list, 2 for a list of such lists.
    depth: int
    # What two expressions holding the same value share, so that a guard on one covers the other.
    key: str
    # The expression as an author writes it.
    text: str
    # The `loop` of a loop over a list of this depth, whose `previtem` and `nextitem` are its items.
    is_loop: bool = False


class _Tested(NamedTuple):
    """A condition once walked: what its value may hold, and the keys of the items that exist when it holds, and when it fails."""

    held: _Held | None
    keys_if_true: list[str]
    keys_if_false: list[str]


class _Binding(NamedTuple):
    """What a name holds, `None` when it holds nothing of a list with gaps, and which of its successive bindings it is."""

    held: _Held | None
    version: int


class _ItemGuardWalker:
    """Walks a template once, in the order it runs.

    What names hold and which items are guarded are kept in place, and every change is journaled, so that leaving a frame or
    a branch undoes its own changes alone: the walk costs what the template holds, however many names and branches it has.
    """

    def __init__(self, *, list_variable_names: set[str]) -> None:
        self.findings: list[UnguardedItemRead] = []
        self._seen_paths: set[str] = set()
        self._bindings: dict[str, _Binding] = {
            name: _Binding(held=_Held(variable_name=name, depth=1, key=f"{name}#0", text=name), version=0) for name in sorted(list_variable_names)
        }
        self._journal: list[tuple[str, _Binding | None]] = []
        self._guarded_keys: dict[str, int] = {}
        self._last_version = 0

    # Names and guards

    def _bind(self, *, name: str, held: _Held | None) -> None:
        """Bind a name to what it holds, under the key that value has, so that a guard on the name covers the same value read otherwise."""
        self._last_version += 1
        self._journal.append((name, self._bindings.get(name)))
        renamed = held._replace(text=name) if held is not None and not held.is_loop else held
        self._bindings[name] = _Binding(held=renamed, version=self._last_version)

    def _with_own_key(self, *, held: _Held) -> _Held:
        """What is held, under a key no other expression has."""
        self._last_version += 1
        return held._replace(key=f"{held.key}?{self._last_version}")

    def _undo_to(self, *, mark: int) -> dict[str, _Binding]:
        """Take back every binding made since `mark`, and return the last one of each name."""
        last_bindings: dict[str, _Binding] = {}
        while len(self._journal) > mark:
            name, previous = self._journal.pop()
            last_bindings.setdefault(name, self._bindings[name])
            if previous is None:
                del self._bindings[name]
            else:
                self._bindings[name] = previous
        return last_bindings

    @contextmanager
    def _frame(self) -> Generator[None, None, None]:
        """A frame of the template: what it binds stays in it."""
        mark = len(self._journal)
        try:
            yield
        finally:
            self._undo_to(mark=mark)

    def _guard(self, *, keys: list[str]) -> None:
        for key in keys:
            self._guarded_keys[key] = self._guarded_keys.get(key, 0) + 1

    def _unguard(self, *, keys: list[str]) -> None:
        for key in keys:
            self._guarded_keys[key] -= 1

    @contextmanager
    def _guarding(self, *, keys: list[str]) -> Generator[None, None, None]:
        self._guard(keys=keys)
        try:
            yield
        finally:
            self._unguard(keys=keys)

    def _may_be_gap(self, *, held: _Held | None) -> bool:
        return held is not None and held.depth == 0 and not held.is_loop and not self._guarded_keys.get(held.key)

    def _record(self, *, held: _Held, path: str) -> None:
        if path in self._seen_paths:
            return
        self._seen_paths.add(path)
        self.findings.append(UnguardedItemRead(variable_name=held.variable_name, path=path, item=None if held.depth else held.text))

    # Statements

    def walk_body(self, *, body: list[nodes.Node]) -> None:
        for statement in body:
            self._walk_statement(node=statement)

    def _walk_frame(self, *, body: list[nodes.Node]) -> None:
        with self._frame():
            self.walk_body(body=body)

    def _walk_statement(self, *, node: nodes.Node) -> None:
        if isinstance(node, nodes.Output):
            for output in node.nodes:
                self._evaluate(node=output)
        elif isinstance(node, nodes.If):
            self._walk_if(node=node)
        elif isinstance(node, nodes.For):
            self._walk_for(node=node)
        elif isinstance(node, nodes.Assign):
            held = self._unless_guarded(held=self._evaluate(node=node.node))
            self._bind_target(target=node.target, held=held)
        elif isinstance(node, nodes.AssignBlock):
            with self._frame():
                self.walk_body(body=node.body)
                if node.filter is not None:
                    self._evaluate(node=node.filter)
            self._bind_target(target=node.target, held=None)
        elif isinstance(node, nodes.With):
            values = [self._unless_guarded(held=self._evaluate(node=value)) for value in node.values]
            with self._frame():
                for target, held in zip(node.targets, values, strict=True):
                    self._bind_target(target=target, held=held)
                self.walk_body(body=node.body)
        elif isinstance(node, (nodes.Macro, nodes.CallBlock)):
            self._walk_macro(node=node)
        elif isinstance(node, nodes.FilterBlock):
            with self._frame():
                self.walk_body(body=node.body)
                self._evaluate(node=node.filter)
        elif isinstance(node, nodes.ScopedEvalContextModifier):
            for option in node.options:
                self._evaluate(node=option)
            self.walk_body(body=node.body)
        elif isinstance(node, nodes.OverlayScope):
            self._evaluate(node=node.context)
            self._walk_frame(body=node.body)
        elif isinstance(node, (nodes.Scope, nodes.Block)):
            self._walk_frame(body=node.body)
        else:
            self._evaluate_children(node=node)

    def _bind_target(self, *, target: nodes.Node, held: _Held | None) -> None:
        if isinstance(target, nodes.Name):
            self._bind(name=target.name, held=held)
            return
        if isinstance(target, nodes.NSRef):
            # The name of the `namespace` is bound anew, so that an index it gives is another one from here on.
            self._bind(name=target.name, held=None)
            return
        # Several targets take apart a list, each of them one of its items. A value taken apart deeper is no longer followed.
        item = held._replace(depth=held.depth - 1) if held is not None and held.depth and not held.is_loop else None
        for part in target.iter_child_nodes():
            if isinstance(part, nodes.Tuple):
                self._bind_target(target=part, held=None)
            else:
                self._bind_target(target=part, held=self._with_own_key(held=item) if item is not None else None)

    def _walk_macro(self, *, node: nodes.Macro | nodes.CallBlock) -> None:
        if isinstance(node, nodes.CallBlock):
            self._evaluate(node=node.call)
        with self._frame():
            for name in sorted(frame_bound_names(node)):
                self._bind(name=name, held=None)
            for default in node.defaults:
                self._evaluate(node=default)
            self.walk_body(body=node.body)
        if isinstance(node, nodes.Macro):
            self._bind(name=node.name, held=None)

    def _walk_if(self, *, node: nodes.If) -> None:
        """An `if` opens no frame: after it, a name holds what any of its branches may have left in it.

        What a branch leaves in a name is read once, as the branch ends, so an `if` costs the total of what its branches hold,
        never each name for each branch.
        """
        mark = len(self._journal)
        # What the branches that bind a name leave in it, by the position of the branch.
        left_by_name: dict[str, dict[int, _Held | None]] = {}
        # The branches whose own condition shows an item to exist, and the first one reached only when the item exists.
        branches_showing: dict[str, set[int]] = {}
        first_branch_past: dict[str, int] = {}
        # A branch is reached when every condition before it fails.
        passed_keys: list[str] = []
        try:
            for position, branch in enumerate((node, *node.elif_)):
                tested = self._test(node=branch.test)
                with self._guarding(keys=tested.keys_if_true):
                    self.walk_body(body=branch.body)
                    self._leave_branch(position=position, mark=mark, left_by_name=left_by_name)
                for key in tested.keys_if_true:
                    branches_showing.setdefault(key, set()).add(position)
                for key in tested.keys_if_false:
                    first_branch_past.setdefault(key, position + 1)
                self._guard(keys=tested.keys_if_false)
                passed_keys += tested.keys_if_false
            else_position = len(node.elif_) + 1
            self.walk_body(body=node.else_)
            self._leave_branch(position=else_position, mark=mark, left_by_name=left_by_name)
        finally:
            self._unguard(keys=passed_keys)

        for name in sorted(left_by_name):
            left_by_position = left_by_name[name]
            left_position, held = next(((index, left) for index, left in left_by_position.items() if left is not None), (None, None))
            # A branch that does not bind the name leaves in it what it held before the `if`.
            previous = self._bindings.get(name)
            previous_held = self._unless_guarded(held=previous.held) if previous is not None else None
            if previous_held is not None:
                nb_positions = else_position + 1
                positions_showing: set[int] = set()
                if self._may_be_gap(held=previous_held):
                    nb_positions = first_branch_past.get(previous_held.key, nb_positions)
                    positions_showing = branches_showing.get(previous_held.key, positions_showing)
                previous_position = next(
                    (index for index in range(nb_positions) if index not in left_by_position and index not in positions_showing), None
                )
                if previous_position is not None and (left_position is None or previous_position < left_position):
                    held = previous_held
            self._bind(name=name, held=self._any_held(candidates=[held]))

    def _leave_branch(self, *, position: int, mark: int, left_by_name: dict[str, dict[int, _Held | None]]) -> None:
        """Take back what a branch of an `if` bound, and note what it leaves in each name, while its guards still hold."""
        for name, binding in self._undo_to(mark=mark).items():
            left_by_name.setdefault(name, {})[position] = self._unless_guarded(held=binding.held)

    def _walk_for(self, *, node: nodes.For) -> None:
        iterated = self._evaluate(node=node.iter)
        # The item and its neighbours are the loop's own: another loop over the same list is at another item.
        looped = self._with_own_key(held=iterated._replace(depth=iterated.depth - 1)) if iterated is not None and iterated.depth else None
        with self._frame():
            self._bind_target(target=node.target, held=looped)
            guarded_keys = self._test(node=node.test).keys_if_true if node.test is not None else []
            target_binding = self._bindings.get(node.target.name) if isinstance(node.target, nodes.Name) else None
            target_held = target_binding.held if target_binding is not None else None
            passes_over_gaps = target_held is not None and target_held.key in guarded_keys
            loop_held = looped._replace(is_loop=True) if looped is not None and not passes_over_gaps else None
            self._bind(name="loop", held=loop_held)
            with self._guarding(keys=guarded_keys):
                self.walk_body(body=node.body)
        self._walk_frame(body=node.else_)

    # Expressions

    def _test(self, *, node: nodes.Node) -> _Tested:
        """Walk a condition once."""
        if isinstance(node, nodes.Not):
            tested = self._test(node=node.node)
            return _Tested(held=None, keys_if_true=tested.keys_if_false, keys_if_false=tested.keys_if_true)
        if isinstance(node, nodes.And):
            left = self._test(node=node.left)
            # The right side is read only when the left one holds, and is then the value of the whole.
            with self._guarding(keys=left.keys_if_true):
                right = self._test(node=node.right)
                right_held = self._unless_guarded(held=right.held)
            # A gap on the left is the value of the whole.
            held = self._any_held(candidates=[self._unless_guarded(held=left.held), right_held])
            return _Tested(held=held, keys_if_true=left.keys_if_true + right.keys_if_true, keys_if_false=[])
        if isinstance(node, nodes.Or):
            left = self._test(node=node.left)
            # The right side is read only when the left one fails.
            with self._guarding(keys=left.keys_if_false):
                right = self._test(node=node.right)
                right_held = self._unless_guarded(held=right.held)
            # A gap on the left gives way to the right, so the left counts only for a list.
            held = self._any_held(candidates=[left.held if left.held is not None and left.held.depth else None, right_held])
            shown_by_both = [key for key in left.keys_if_true if key in right.keys_if_true]
            return _Tested(held=held, keys_if_true=shown_by_both, keys_if_false=left.keys_if_false + right.keys_if_false)
        held = self._evaluate(node=node)
        return _Tested(held=held, keys_if_true=[held.key] if held is not None and self._may_be_gap(held=held) else [], keys_if_false=[])

    def _evaluate_children(self, *, node: nodes.Node) -> None:
        for child in node.iter_child_nodes():
            if isinstance(child, nodes.Stmt):
                self._walk_statement(node=child)
            else:
                self._evaluate(node=child)

    def _evaluate(self, *, node: nodes.Node) -> _Held | None:
        """Walk an expression once, recording the unguarded reads in it, and return what it holds of a list with gaps."""
        if isinstance(node, nodes.Name):
            binding = self._bindings.get(node.name)
            return binding.held if binding is not None else None
        if isinstance(node, nodes.Getattr):
            return self._evaluate_attribute(node=node)
        if isinstance(node, nodes.Getitem):
            return self._evaluate_subscript(node=node)
        if isinstance(node, nodes.Filter):
            return self._evaluate_filter(node=node)
        if isinstance(node, nodes.CondExpr):
            tested = self._test(node=node.test)
            with self._guarding(keys=tested.keys_if_true):
                chosen = self._unless_guarded(held=self._evaluate(node=node.expr1))
            with self._guarding(keys=tested.keys_if_false):
                other = self._unless_guarded(held=self._evaluate(node=node.expr2)) if node.expr2 is not None else None
            return self._any_held(candidates=[chosen, other])
        if isinstance(node, (nodes.And, nodes.Or, nodes.Not)):
            return self._test(node=node).held
        if isinstance(node, nodes.Add):
            # Two lists put end to end hold the items of both.
            added = [self._evaluate(node=node.left), self._evaluate(node=node.right)]
            return self._any_held(candidates=[held if held is not None and held.depth else None for held in added])
        self._evaluate_children(node=node)
        return None

    def _unless_guarded(self, *, held: _Held | None) -> _Held | None:
        """What is held, or `None` for an item a guard has shown to exist, whose value leaves the guard with it."""
        if held is not None and held.depth == 0 and not held.is_loop and not self._may_be_gap(held=held):
            return None
        return held

    def _any_held(self, *, candidates: list[_Held | None]) -> _Held | None:
        """What a value holds when it is one of several: whatever one of them may hold, under a key of its own, since a guard on
        one says nothing of the others.
        """
        held = next((held for held in candidates if held is not None), None)
        return self._with_own_key(held=held) if held is not None else None

    def _evaluate_attribute(self, *, node: nodes.Getattr) -> _Held | None:
        held = self._evaluate(node=node.node)
        if held is None:
            return None
        if held.is_loop:
            return self._neighbour(loop_held=held, name=node.attr)
        if held.depth:
            return held if node.attr in _LIST_ATTRIBUTES else None
        if self._may_be_gap(held=held):
            self._record(held=held, path=f"{held.text}.{node.attr}")
        return None

    def _neighbour(self, *, loop_held: _Held, name: Any) -> _Held | None:
        """The item before or after the loop's, when `name` reads one of them."""
        if name not in _NEIGHBOUR_ATTRIBUTES:
            return None
        return loop_held._replace(key=f"{loop_held.key}.{name}", text=f"loop.{name}", is_loop=False)

    def _evaluate_subscript(self, *, node: nodes.Getitem) -> _Held | None:
        held = self._evaluate(node=node.node)
        self._evaluate(node=node.arg)
        if held is None:
            return None
        if held.is_loop:
            return self._neighbour(loop_held=held, name=node.arg.value) if isinstance(node.arg, nodes.Const) else None
        if held.depth == 0:
            if self._may_be_gap(held=held):
                self._record(held=held, path=f"{held.text}[{_index_text(index=node.arg)}]")
            return None
        if isinstance(node.arg, nodes.Const) and isinstance(node.arg.value, str):
            return held if node.arg.value in _LIST_ATTRIBUTES else None
        list_text = f"({held.text})" if " | " in held.text else held.text
        part = held._replace(key=f"{held.key}[{self._index_key(index=node.arg)}]", text=f"{list_text}[{_index_text(index=node.arg)}]")
        return part if isinstance(node.arg, nodes.Slice) else part._replace(depth=held.depth - 1)

    def _index_key(self, *, index: nodes.Node) -> str:
        """What two equal arguments share: how they are written, and which binding each name in them reads. One drawn at random
        shares nothing.
        """
        if any(filter_node.name == "random" for filter_node in (index, *index.find_all(nodes.Filter)) if isinstance(filter_node, nodes.Filter)):
            self._last_version += 1
            return f"?{self._last_version}"
        versions = [f"{name.name}#{binding.version}" for name in index.find_all(nodes.Name) if (binding := self._bindings.get(name.name)) is not None]
        if isinstance(index, nodes.Name) and (binding := self._bindings.get(index.name)) is not None:
            versions.append(f"{index.name}#{binding.version}")
        return f"{index!r}{versions}"

    def _evaluate_filter(self, *, node: nodes.Filter) -> _Held | None:
        held = self._evaluate(node=node.node) if node.node is not None else None
        held_arguments = [self._evaluate(node=argument) for argument in node.args]
        held_keywords = {str(keyword.key): self._evaluate(node=keyword.value) for keyword in node.kwargs}
        if node.name in _DEFAULT_FILTERS:
            fallback = self._unless_guarded(held=held_arguments[0] if held_arguments else held_keywords.get("default_value"))
            replaces_gaps = held is not None and held.depth == 0 and _replaces_false_values(node=node)
            return self._any_held(candidates=[None if replaces_gaps else held, fallback]) if fallback is not None or replaces_gaps else held
        if held is None or held.is_loop:
            return None
        if held.depth == 0:
            if node.name == "attr" and self._may_be_gap(held=held):
                self._record(held=held, path=f"{held.text} | attr({_index_text(index=node.args[0]) if node.args else '…'})")
            return None
        if held.depth == 1 and (field_name := _field_read_of_each_item(node=node)) is not None:
            self._record(held=held, path=f"{held.text} | {node.name}({field_name})")
            return None
        if node.name == "select" and held.depth == 1 and not node.args:
            return None
        text = f"{held.text} | {node.name}"
        if node.name in _ITEM_KEEPING_FILTERS:
            depth = held.depth
        elif node.name in _GROUPING_FILTERS:
            depth = held.depth + 1
        elif node.name in _ONE_ITEM_FILTERS:
            depth = held.depth - 1
            text = f"({text})"
        else:
            return None
        # Two calls of a filter give one value only when their arguments are the same, and two draws never do.
        arguments_key = ",".join([self._index_key(index=argument) for argument in (*node.args, *node.kwargs)])
        filtered = held._replace(depth=depth, key=f"{held.key}|{node.name}({arguments_key})", text=text)
        return self._with_own_key(held=filtered) if node.name == "random" else filtered


def _index_text(*, index: nodes.Node) -> str:
    if isinstance(index, nodes.Const):
        return repr(index.value)
    return index.name if isinstance(index, nodes.Name) else "…"


def _names_a_field(*, argument: nodes.Node) -> bool:
    """Whether a filter's `attribute` names a field: `none` is as good as leaving it out."""
    return not (isinstance(argument, nodes.Const) and argument.value is None)


def _field_read_of_each_item(*, node: nodes.Filter) -> str | None:
    """How a filter applied to a list names the field it reads of each item, `None` when it reads none."""
    for keyword in node.kwargs:
        if keyword.key == "attribute":
            return f"attribute={_index_text(index=keyword.value)}" if _names_a_field(argument=keyword.value) else None
    place = _FIELD_ARGUMENT_PLACES.get(node.name)
    if place is not None and len(node.args) > place:
        return _index_text(index=node.args[place]) if _names_a_field(argument=node.args[place]) else None
    if node.name == "map" and len(node.args) > 1 and isinstance(node.args[0], nodes.Const) and node.args[0].value == "attr":
        return f"'attr', {_index_text(index=node.args[1])}"
    return None


def _replaces_false_values(*, node: nodes.Filter) -> bool:
    """Whether a `default` filter gives its fallback for a value that is there but false, as a gap is: its second argument says so."""
    boolean_argument = next((keyword.value for keyword in node.kwargs if keyword.key == "boolean"), node.args[1] if len(node.args) > 1 else None)
    return isinstance(boolean_argument, nodes.Const) and bool(boolean_argument.value)


def detect_unguarded_item_reads(
    *,
    template_category: TemplateCategory,
    template_source: str,
    list_variable_names: set[str],
) -> list[UnguardedItemRead]:
    """Return every read of a field of an item that may be missing which no guard covers.

    Args:
        template_category: Category of the template (LLM_PROMPT, EXPRESSION, etc.)
        template_source: Jinja2 template source (sigils already rewritten to Jinja2).
        list_variable_names: Names of the pipe's inputs declared `X?[]`.

    Returns:
        One entry per distinct read, in template order.

    Raises:
        Jinja2DetectVariablesError: If the template cannot be parsed.
    """
    if not list_variable_names:
        return []
    jinja2_env = make_jinja2_env_without_loader(template_category=template_category)
    try:
        parsed_ast = read_jinja2_template(jinja2_env=jinja2_env, template_source=template_source)
    except TemplateSyntaxError as syntax_error:
        msg = f"Jinja2 guard lint — syntax error: '{syntax_error}', template_category: {template_category}, template_source:\n{template_source}"
        raise Jinja2DetectVariablesError(msg) from syntax_error

    walker = _ItemGuardWalker(list_variable_names=list_variable_names)
    walker.walk_body(body=parsed_ast.body)
    return walker.findings
