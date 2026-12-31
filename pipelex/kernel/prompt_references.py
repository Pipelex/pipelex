"""How a prompt names the images and documents it wants out of working memory.

These describe a *resolution* — "the variable at this path holds an `ImageContent`, fetch it and
register it" — which is execution semantics, not language. They live here rather than under
`pipe_operators/` because the kernel is what resolves them, and a kernel-layer module may not
import an interpreter-layer one; the blueprints that parse `.mthds` into them import upward, which
is the sanctioned direction. Same move `core/` made with `ConceptProviderAbstract`: the semantics
migrate to the layer that owns them, and the language artifact keeps its parse-and-validate role.
"""

from enum import StrEnum

from pydantic import BaseModel, Field
from typing_extensions import override

from pipelex.tools.jinja2.item_paths import LIST_ITEM_SEGMENT, split_path_segments


class FileReference(BaseModel):
    """The path a template reads a file at, whatever its kind.

    A path may cross a list, when the template reads it through a loop variable: `claims[].form` is the form of each item of
    `claims`. The files at such a path are known when the prompt is assembled, and each is sent only if the template prints it.
    """

    variable_path: str = Field(description="The variable path referenced in the template, e.g., 'portrait', 'doc.cover', 'claims[].form'")

    @property
    def segments(self) -> tuple[str, ...]:
        """The path's segments, `("claims", "[]", "form")`."""
        return split_path_segments(path=self.variable_path)

    @property
    def root_name(self) -> str:
        """The input the path starts from."""
        return self.segments[0]

    @property
    def is_read_from_items(self) -> bool:
        """Whether the path crosses a list, so that it names a file of each item."""
        return LIST_ITEM_SEGMENT in self.segments


class ImageReferenceKind(StrEnum):
    """The kind of image reference in a template."""

    DIRECT = "direct"
    """Direct reference to an ImageContent variable, e.g., {{ portrait }}"""

    DIRECT_LIST = "direct_list"
    """Direct reference to a ListContent of ImageContent, e.g., {{ photos }}"""

    NESTED = "nested"
    """Reference with | with_images filter for nested image extraction,
    e.g., {{ document | with_images }}"""


class ImageReference(FileReference):
    """Represents an image reference found in a template.

    This model captures:
    - The variable path referenced in the template
    - The kind of reference (direct, list, or nested with filter)

    A nested reference does not say where its structure holds images: the `with_images` filter finds them in the value
    when the prompt is rendered.
    """

    kind: ImageReferenceKind = Field(description="The kind of image reference")

    is_optional: bool = Field(
        default=False,
        description=(
            "Whether the input the path starts from is declared optional (`Image?`, `Album?`). An optional input that is absent is "
            "skipped when the prompt is assembled, so the template's guard renders it out; a required one that is absent is refused."
        ),
    )

    @override
    def __str__(self) -> str:
        match self.kind:
            case ImageReferenceKind.DIRECT:
                return f"ImageReference(DIRECT: {self.variable_path})"
            case ImageReferenceKind.DIRECT_LIST:
                return f"ImageReference(DIRECT_LIST: {self.variable_path})"
            case ImageReferenceKind.NESTED:
                return f"ImageReference(NESTED: {self.variable_path})"


class DocumentReferenceKind(StrEnum):
    """The kind of document reference in a template."""

    DIRECT = "direct"
    """Direct reference to a DocumentContent variable, e.g., {{ report }}"""

    DIRECT_LIST = "direct_list"
    """Direct reference to a ListContent of DocumentContent, e.g., {{ documents }}"""


class DocumentReference(FileReference):
    """Represents a document reference found in a template.

    This model captures:
    - The variable path referenced in the template
    - The kind of reference (direct or list)
    """

    kind: DocumentReferenceKind = Field(description="The kind of document reference")

    is_optional: bool = Field(
        default=False,
        description=(
            "Whether the input the path starts from is declared optional (`Image?`, `Album?`). An optional input that is absent is "
            "skipped when the prompt is assembled, so the template's guard renders it out; a required one that is absent is refused."
        ),
    )

    @override
    def __str__(self) -> str:
        match self.kind:
            case DocumentReferenceKind.DIRECT:
                return f"DocumentReference(DIRECT: {self.variable_path})"
            case DocumentReferenceKind.DIRECT_LIST:
                return f"DocumentReference(DIRECT_LIST: {self.variable_path})"
