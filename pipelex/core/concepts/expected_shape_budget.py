"""The bound on the examples of a concept's shape that Pipelex writes.

An example of a concept's shape expands every nested concept each time a field reaches it, so a concept whose fields each
hold several fields of the next one describes an example that multiplies at every level. Every example written in the
JSON or Python format is therefore bounded by `[interpreter.method_limits] max_expected_shape_fields`: the example a
refused input's message quotes, an inputs template and an output's rendering (`StuffSpec.render_stuff_spec`). The
modules defining a stuff spec sit below the configuration's imports, so each caller reads the bound here and passes it.
"""

from pipelex.config import get_config


def expected_shape_field_budget() -> int:
    """The most fields an example of a concept's shape renders before a nested concept is named rather than expanded."""
    return get_config().interpreter.method_limits.max_expected_shape_fields
