"""The images and documents a prompt's operator registered, carried to the leaf that renders the prompt.

Prompt assembly (`pipelex.kernel.prompt_assembly.PromptFiles`) numbers every image and document a prompt references
before any template renders. Since prompts render in their content-generation leaf, which on a host runtime is an
activity, the registration happens in the operator, where working memory is, and its result travels to the leaf in
this shape: the leaf rebuilds the same registry from it, so the numbering it renders is the one the operator decided.
It carries no file's bytes, only the contents and documents the operator found, which name their files by URL.

Each image crosses as a plain `ImageContent`, never as the class a concept refining `Image` generated for the run: a
leaf on a host runtime decodes its assignment where the method's bundle was never loaded, so a generated class name
would not resolve there, and the leaf reads nothing but the native fields (`native_content_of`).
"""

from pydantic import BaseModel, ConfigDict, Field, field_validator

from pipelex.cogt.document.prompt_document import PromptDocument
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.native_content import native_content_of
from pipelex.errors.problem import PipelexProblem
from pipelex.tools.typing.pydantic_utils import empty_list_factory_of


class ItemFiles(BaseModel):
    """A path crossing a list, `claims[].form`, whose files the leaf finds in its own memory and numbers as they are printed."""

    model_config = ConfigDict(frozen=True)

    path: str
    is_list: bool = Field(description="Whether each value at the path is a list of files, rather than one file.")


class PromptFileRegistrations(BaseModel):
    """The state of a prompt's file registry once every reference was registered and before any template rendered.

    Attributes:
        images: Every directly referenced image, in registry order, deduplicated by URL, each as a plain `ImageContent`
            whatever concept refining `Image` it had in the run.
        image_registry_indices: Each directly referenced image's 0-based registry index, keyed by its variable path,
            a list's items keyed `album[1]`, `album[2]`.
        list_image_paths: The variable paths of the image lists the prompt references.
        documents: Each referenced document keyed by its variable path, in the order its token numbers it.
        list_document_paths: The variable paths of the document lists the prompt references.
        missing_item_reasons: Why each missing item of a referenced list is missing, keyed by its place as the items are,
            `album[2]`: the list's token prints it there.
        item_images: The paths of the images the templates read from the items of a list.
        item_documents: The paths of the documents they read so.
        unnumbered_documents: The documents at those paths, keyed by their place, `claims[2].form`. Each takes a number if a
            template prints it, and is not sent otherwise.
        unsendable_documents: Why each document at those paths that cannot be sent cannot, keyed by its place: it has no
            address, or it could not be converted. The loop may skip it, so the render fails only if a template prints it.
        dynamic_input_names: The inputs declared `Dynamic`, whose files no reference names and the render refuses to print.
        referenced_file_count: How many files the references name, one counted at each reference: the maps above hold a path
            once, even when both the system prompt and the prompt reference it.
    """

    model_config = ConfigDict(frozen=True)

    images: list[ImageContent] = Field(default_factory=empty_list_factory_of(ImageContent))
    image_registry_indices: dict[str, int] = Field(default_factory=dict)
    list_image_paths: list[str] = Field(default_factory=list)
    documents: dict[str, PromptDocument] = Field(default_factory=dict)
    list_document_paths: list[str] = Field(default_factory=list)
    missing_item_reasons: dict[str, str] = Field(default_factory=dict)
    item_images: list[ItemFiles] = Field(default_factory=empty_list_factory_of(ItemFiles))
    item_documents: list[ItemFiles] = Field(default_factory=empty_list_factory_of(ItemFiles))
    unnumbered_documents: dict[str, PromptDocument] = Field(default_factory=dict)
    unsendable_documents: dict[str, PipelexProblem] = Field(default_factory=dict)
    dynamic_input_names: list[str] = Field(default_factory=list)
    referenced_file_count: int = 0

    @field_validator("images", mode="after")
    @classmethod
    def _carry_each_image_as_its_native_class(cls, images: list[ImageContent]) -> list[ImageContent]:
        """Each image as a plain `ImageContent`, so a worker that never loaded the method's bundle decodes it."""
        return [native_content_of(content=image, native_class=ImageContent) for image in images]

    def with_documents(self, *, documents: list[PromptDocument]) -> "PromptFileRegistrations":
        """The same registrations with each numbered document replaced by the one at its position, such as its readable PDF.

        Raises:
            ValueError: The number of documents given is not the number registered.
        """
        if len(documents) != len(self.documents):
            msg = f"Replacing {len(self.documents)} registered prompt documents needs as many documents, got {len(documents)}."
            raise ValueError(msg)
        return self.model_copy(update={"documents": dict(zip(self.documents, documents, strict=True))})

    def with_unnumbered_documents(self, *, documents: dict[str, PromptDocument], problems: dict[str, PipelexProblem]) -> "PromptFileRegistrations":
        """The same registrations with the unnumbered documents replaced, by path, and those that failed given their problem.

        Raises:
            ValueError: The paths given are not those of the unnumbered documents, each once.
        """
        if sorted([*documents, *problems]) != sorted(self.unnumbered_documents):
            msg = "Replacing the unnumbered prompt documents needs one document or one problem for each of their paths."
            raise ValueError(msg)
        return self.model_copy(update={"unnumbered_documents": dict(documents), "unsendable_documents": {**self.unsendable_documents, **problems}})
