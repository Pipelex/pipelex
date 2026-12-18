"""A file of the method a graph was drawn from, as a graph page embeds it beside the graph.

A run's graph records what its pipes did, never the words the method gives them. The viewer reads those words, and the
default readings it derives when the author wrote none, from the method's own `.mthds` files, so a page holds them in its
`mthds-sources` element. A caller that holds no source, such as one drawing a saved `graphspec.json`, leaves the element out.
"""

from pydantic import BaseModel, ConfigDict, Field


class MethodSource(BaseModel):
    """One `.mthds` file of a method: a name, unique among the files embedded together, and the file's whole text."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1, description="The file's path in its method's folder, or its bare name: never a path of this host")
    content: str = Field(description="The file's text, as it was parsed for the run")
