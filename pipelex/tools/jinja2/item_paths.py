"""The paths a template reads, whose segments may stand for "an item of the list": `claims[].form`.

A loop variable stands for an item of the list it iterates, so what a template reads through one is a path crossing that
list: `{% for claim in claims %}{{ claim.form }}` reads the `form` of each item of `claims`. Written as text the item
follows the list it belongs to, and as segments it is one of its own, `("claims", "[]", "form")`.
"""

# The segment standing for "an item of the list" in a path reached through a loop variable.
LIST_ITEM_SEGMENT = "[]"


def join_path_segments(*, segments: tuple[str, ...]) -> str:
    """`("claims", "[]", "form")` as `claims[].form`."""
    return ".".join(segments).replace(f".{LIST_ITEM_SEGMENT}", LIST_ITEM_SEGMENT)


def split_path_segments(*, path: str) -> tuple[str, ...]:
    """`claims[].form` as `("claims", "[]", "form")`."""
    return tuple(path.replace(LIST_ITEM_SEGMENT, f".{LIST_ITEM_SEGMENT}").split("."))
