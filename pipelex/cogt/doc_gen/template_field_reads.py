"""Which input fields an office template reads, as an engine's checker reports them, and whether one template reads what another does.

Part of the plugin contract, beside the template check (`template_check.py`). An engine that fills template files may
override its worker's `read_template_fields`, which answers with the **field paths** a template reads from the step's
inputs, in one form whatever the format, so that run setup can hold a template the run's host binds to a role to the
fields the step's own template prints (`pipelex.pipeline.doc_gen_template_bindings`).

**A field path** names a value of the step's declared inputs (`TemplateCheckRequest.inputs`) by the names the inputs
declare, never as the template spells them. It starts with an input's name, then each field it goes through, joined by
dots, and an item of a list is written `[]` right after the list: `letter`, `invoice.number`, `invoice.customer.name`,
`invoice.line_items[].amount`, and for an input that is itself a list, `invoices[].number`. So an Excel cell named
`InvoiceCustomerName`, a PowerPoint text shape named `invoice_customer_name` and the Word tag
`{{ invoice.customer.name }}` all read `invoice.customer.name`; an Excel Table or a PowerPoint table named `LineItems`
that fills `invoice.line_items` reads `invoice.line_items`, and its column bound to `amount` reads
`invoice.line_items[].amount`, as the tag `{{ item.amount }}` in a loop over `invoice.line_items` does. A path stops at a
value whose shape is not declared (`InputShapeKind.ANY`), such as a JSON input: whatever the template reads under it,
the path is the undeclared value's own.

**One template covers another** when, for every path the other reads, it reads that path or a path under it:
`invoice.line_items[].amount` covers `invoice.line_items` and `invoice`, and nothing covers `invoice.number` but itself
or a path under it. So a checker may report the paths a template reads whole, its leaves, or both; the comparison is the
same.
"""

from collections.abc import Iterable
from typing import Final

from pydantic import BaseModel, ConfigDict, Field, field_validator

# What stands for an item of a list in a field path, written right after the list's name: `invoice.line_items[].amount`.
FIELD_PATH_LIST_ITEM: Final[str] = "[]"


def field_path_segments(*, path: str) -> tuple[str, ...] | None:
    """The segments of a field path, an item of a list being its own segment `[]`; None when `path` is not a field path.

    `invoice.line_items[].amount` has the segments `invoice`, `line_items`, `[]` and `amount`. A field path is a
    non-empty sequence of names, each a Python identifier followed by any number of `[]`, joined by dots.
    """
    segments: list[str] = []
    for part in path.split("."):
        name = part
        nb_items = 0
        while name.endswith(FIELD_PATH_LIST_ITEM):
            name = name[: -len(FIELD_PATH_LIST_ITEM)]
            nb_items += 1
        if not name.isidentifier():
            return None
        segments.append(name)
        segments.extend([FIELD_PATH_LIST_ITEM] * nb_items)
    return tuple(segments)


class TemplateFieldReads(BaseModel):
    """The input field paths an office template reads, as its engine's checker reports them (`read_template_fields`)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    paths: frozenset[str] = Field(
        description=(
            "Every field path of the step's inputs the template reads, as the inputs declare the names: an input's name, then "
            "each field through, joined by dots, with `[]` after a list for its item, such as `invoice.line_items[].amount`"
        )
    )

    @field_validator("paths")
    @classmethod
    def _validate_paths(cls, value: frozenset[str]) -> frozenset[str]:
        malformed = sorted(path for path in value if field_path_segments(path=path) is None)
        if malformed:
            quoted = ", ".join(f"'{path}'" for path in malformed)
            msg = (
                f"A template's field reads hold paths that are not field paths: {quoted}. A field path is an input's name, then "
                "each field it goes through, joined by dots, with '[]' after a list for its item, such as 'invoice.line_items[].amount'."
            )
            raise ValueError(msg)
        return value


def uncovered_field_paths(*, required: Iterable[str], reads: TemplateFieldReads) -> list[str]:
    """The paths of `required` that `reads` does not cover, sorted: those it reads neither as such nor through a path under them.

    Args:
        required: The field paths a template must read: what the step's own template reads, or the step's input names.
        reads: What the template to judge reads.

    Returns:
        The required paths not covered, sorted; empty when the template reads every one.
    """
    read_segments = [segments for path in reads.paths if (segments := field_path_segments(path=path)) is not None]
    uncovered: set[str] = set()
    for required_path in required:
        required_segments = field_path_segments(path=required_path)
        if required_segments is None or not any(segments[: len(required_segments)] == required_segments for segments in read_segments):
            uncovered.add(required_path)
    return sorted(uncovered)
