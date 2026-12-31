"""Refuse a prompt that would print, as text, a file an input declared `Dynamic` holds.

A prompt sends an image or a document as a file because its input is declared as one: the references are resolved when
the method loads, from the declared concepts. `Dynamic` says nothing of what its value is, so a file it holds has no
reference, and printing it would write its URL into the prompt: the model would answer about that string with nothing
saying it never saw the file. So the run is refused, naming the input and what to declare it as.

The question is asked when a value is printed, which is the only moment that tells a template printing the file from one
asking whether it is there, reading its caption, or printing it in a branch this run does not take. It is asked before
any model is called, since a prompt is rendered before it is sent. A structure printed whole is written as text whatever
its input is declared as, so it is not refused; a file read through one of its fields is.

The sources of a `SearchResult` cite web pages, are typed as documents, and are printed as text by every prompt, so they
are no file here either (`template_document_analyzer.py`).
"""

from collections.abc import Collection, Mapping
from enum import StrEnum
from typing import Any, NamedTuple, cast

from pydantic import BaseModel
from typing_extensions import override

from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.gap_content import GapContent
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.search_result_content import SearchResultContent
from pipelex.core.stuffs.stuff_artefact import StuffArtefact, stuff_of_artefact
from pipelex.kernel.exceptions import UndeclaredPromptFileError
from pipelex.tools.jinja2.print_guard import PrintGuard


class PresentedFiles(StrEnum):
    """The files the text being rendered can present to its model beside itself, which decides what the refusal advises."""

    IMAGES_AND_DOCUMENTS = "images_and_documents"
    IMAGES = "images"
    """An image generation prompt: its model receives images only."""
    NONE = "none"
    """A judge's question: the prompt beside it presents the files."""


class _HeldFile(NamedTuple):
    # Kept so that its identity, which the file is found by, cannot be reused while the guard lives.
    content: ImageContent | DocumentContent
    input_name: str
    path: str


# What a stuff's concept says nothing more about than `Dynamic` does, so declaring it would not send the file.
_CONCEPTS_WITHOUT_FIELDS = frozenset(
    {NativeConceptCode.DYNAMIC.concept_ref, NativeConceptCode.ANYTHING.concept_ref, NativeConceptCode.COMPOSITE.concept_ref}
)


class UndeclaredFileGuard(PrintGuard):
    """Refuses to print the images and documents held by the inputs declared `Dynamic`, each found by its identity."""

    def __init__(self, *, presented_files: PresentedFiles) -> None:
        self._presented_files = presented_files
        self._files_by_identity: dict[int, _HeldFile] = {}
        self._held_concept_refs: dict[str, str] = {}
        self._mixed_list_names: set[str] = set()

    @classmethod
    def make_for_inputs(
        cls, *, context: Mapping[str, Any], dynamic_input_names: Collection[str], presented_files: PresentedFiles
    ) -> "UndeclaredFileGuard | None":
        """The guard of one render over ``context``, or ``None`` when no input declared `Dynamic` holds a file in this run."""
        guard = cls(presented_files=presented_files)
        for input_name in dynamic_input_names:
            value = context.get(input_name)
            if isinstance(value, StuffArtefact):
                stuff = stuff_of_artefact(artefact=value)
                guard._held_concept_refs[input_name] = stuff.concept.concept_ref
                value = stuff.content
            guard._index_files(input_name=input_name, root=value)
            # A gap of a list is no file and no other value: it prints its reason, so it mixes nothing in.
            items = [item for item in _items_of(value=value) or [] if not isinstance(item, GapContent)]
            if not (all(isinstance(item, ImageContent) for item in items) or all(isinstance(item, DocumentContent) for item in items)):
                guard._mixed_list_names.add(input_name)
        return guard if guard._files_by_identity else None

    def _index_files(self, *, input_name: str, root: Any) -> None:
        walked: set[int] = set()
        pending: list[tuple[str, Any]] = [(input_name, root)]
        while pending:
            path, held = pending.pop()
            if id(held) in walked:
                continue
            walked.add(id(held))
            if isinstance(held, (ImageContent, DocumentContent)):
                self._files_by_identity.setdefault(id(held), _HeldFile(content=held, input_name=input_name, path=path))
            elif isinstance(held, SearchResultContent):
                continue
            elif (items := _items_of(value=held)) is not None:
                pending.extend((f"{path}[{position}]", item) for position, item in enumerate(items, start=1))
            elif isinstance(held, BaseModel):
                fields = {**vars(held), **(held.model_extra or {})}
                pending.extend((f"{path}.{field_name}", field_value) for field_name, field_value in fields.items())
            elif isinstance(held, dict):
                # The keys are the run's data, which an error message never quotes
                pending.extend((f"{path}[]", entry) for entry in cast("dict[Any, Any]", held).values())

    @override
    def check(self, *, value: Any) -> None:
        checked: set[int] = set()
        pending: list[Any] = [value]
        while pending:
            candidate = pending.pop(0)
            if id(candidate) in checked:
                continue
            checked.add(id(candidate))
            printed = stuff_of_artefact(artefact=candidate).content if isinstance(candidate, StuffArtefact) else candidate
            held_file = self._files_by_identity.get(id(printed))
            if held_file is not None:
                raise self._make_refusal(held_file=held_file)
            # A list or a mapping writes what it holds; a structure is written as text whatever its input is declared as
            if (items := _items_of(value=printed)) is not None:
                pending.extend(items)
            elif isinstance(printed, dict):
                pending.extend(cast("dict[Any, Any]", printed).values())

    def _make_refusal(self, *, held_file: _HeldFile) -> UndeclaredPromptFileError:
        is_image = isinstance(held_file.content, ImageContent)
        file_concept = NativeConceptCode.IMAGE if is_image else NativeConceptCode.DOCUMENT
        input_name = held_file.input_name
        where = "" if held_file.path == input_name else f", at '{held_file.path}'"
        finding = (
            f"The input '{input_name}' is declared `Dynamic` and holds {'an image' if is_image else 'a document'} in this run{where}, "
            "which the prompt would write as text"
        )

        if self._presented_files is PresentedFiles.IMAGES and not is_image:
            msg = (
                f"{finding}. An image generation model receives images only, so no declaration sends it a document: "
                "print a text field of the document instead, such as its title, or give the input an image or a text."
            )
            return UndeclaredPromptFileError(msg, input_name=input_name, expected=None)

        remedy, expected = self._remedy_for(held_file=held_file, file_concept=file_concept)
        match self._presented_files:
            case PresentedFiles.IMAGES_AND_DOCUMENTS | PresentedFiles.IMAGES:
                msg = f"{finding} instead of sending it to the model as a file: {remedy}."
            case PresentedFiles.NONE:
                msg = f"{finding}. Only the pipe's `prompt` presents files, never a question, so read it in `prompt`: {remedy}."
        return UndeclaredPromptFileError(msg, input_name=input_name, expected=expected)

    def _remedy_for(self, *, held_file: _HeldFile, file_concept: NativeConceptCode) -> tuple[str, str | None]:
        """What makes the prompt send the file, and the concept to declare the input as when that alone does it."""
        input_name = held_file.input_name
        if held_file.path == input_name:
            return f"declare '{input_name}' as `{file_concept}`, or as a concept refining `{file_concept}`", file_concept.concept_ref

        if "." not in held_file.path:
            if input_name in self._mixed_list_names:
                file_nouns = "images" if file_concept is NativeConceptCode.IMAGE else "documents"
                return f"a declared list holds one kind of value, so give its {file_nouns} an input of their own, declared `{file_concept}[]`", None
            return f"declare '{input_name}' as `{file_concept}[]`, or as a list of a concept refining `{file_concept}`", file_concept.concept_ref

        held_concept_ref = self._held_concept_refs.get(input_name)
        if held_concept_ref in _CONCEPTS_WITHOUT_FIELDS:
            held_concept_ref = None
        field_path, _, path_in_item = held_file.path.partition("[")
        if field_path == input_name:
            declared = (
                f"`{held_concept_ref}[]`, a list of the concept its items hold, or as a list of another whose structure declares that field"
                if held_concept_ref
                else "a list of a concept whose structure declares that field"
            )
            return f"declare '{input_name}' as {declared} as `{file_concept}`, and print the field itself in a loop over the list", held_concept_ref

        declared = (
            f"`{held_concept_ref}`, the concept it holds, or as another whose structure declares that field as `{file_concept}`"
            if held_concept_ref
            else f"a concept whose structure declares that field as `{file_concept}`"
        )
        if "." in path_in_item:
            return f"declare '{input_name}' as {declared}, and print the field itself in a loop over '{field_path}'", held_concept_ref
        return f"declare '{input_name}' as {declared}, and print the field itself, `${field_path}`", held_concept_ref


def _items_of(*, value: Any) -> list[Any] | None:
    """The items of a list, whichever way it is held, or ``None`` for any other value."""
    if isinstance(value, ListContent):
        return cast("ListContent[Any]", value).items
    if isinstance(value, (list, tuple)):
        return list(cast("list[Any] | tuple[Any, ...]", value))
    return None
