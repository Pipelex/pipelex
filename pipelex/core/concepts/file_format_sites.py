"""Where the files of a value sit, and the file formats each of them may be (spec: mthds-format.md, "File Formats").

A value of a file-valued concept is a file, and so is each item of a plural one. A structured value holds a file in a field
typed by a file-valued concept, or in each item of a `list` field whose items are. Each of those sites has its effective
file formats: an input slot's or an output's own list, else its concept's; a field's own list, else the concept it holds.
A value walks down to a file by a path of field names and list positions, and the site a file sits at is found by
walking the same path down the concepts.

A failing file is named by the dotted path from the checked value to its `mime_type`: `mime_type` when the value is the
file, an item of a plural value included, and the field names leading to it followed by `mime_type` otherwise, such as
`contract.mime_type`. A list position adds no segment.

The concepts are read from the library the run is loaded with: a site whose concept the library does not hold, or a
field it does not declare, has no formats, and a file there is checked against none.
"""

from collections.abc import Callable, Sequence
from typing import NamedTuple

from pipelex.core.concepts.concept import Concept
from pipelex.core.concepts.concept_meaning_resolution import library_key_of_concept_ref
from pipelex.core.concepts.concept_structure_blueprint import ConceptStructureBlueprint, ConceptStructureBlueprintFieldType
from pipelex.core.pipes.inputs.input_stuff_specs import InputStuffSpecs
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.file_content import FileContent
from pipelex.language.file_formats import is_unknown_media_type
from pipelex.tools.misc.audio_file_types import sniff_audio_mime_type
from pipelex.tools.misc.filetype_utils import identify_mime_type

MIME_TYPE_SEGMENT = "mime_type"
"""The member of a file value its media type rides, the last segment of a failing file's path."""

MAX_REFINEMENT_WALK = 64
"""How far a field's declaring concept is looked for along `refines`, which a library refuses to make cyclic anyway."""


class FileFormatSite(NamedTuple):
    """The file formats a file at one site may be, and the path that names the file's media type."""

    formats: list[str] | None
    """The site's effective file formats, `None` when it has none, which checks nothing."""
    mime_type_path: str
    """The dotted path from the checked value to the file's `mime_type`: `mime_type`, or `contract.mime_type`."""


ConceptLookup = Callable[[str], Concept | None]
"""Reads a concept by the key the library holds it under, `None` when it holds none."""


class FileFormatSites:
    """The file-format sites of one value: an input slot's, or a pipe's output.

    Args:
        root_formats: The effective file formats of the value itself: the slot's own list, else its concept's.
        root_concept: The concept typing the value, whose structure leads to the files its fields hold.
        lookup: How a concept a field names is read from the run's library.
    """

    def __init__(self, *, root_formats: Sequence[str] | None, root_concept: Concept | None, lookup: ConceptLookup) -> None:
        self._root_formats = list(root_formats) if root_formats is not None else None
        self._root_concept = root_concept
        self._lookup = lookup

    def site_at(self, *, path: Sequence[str | int]) -> FileFormatSite:
        """The site of the file at `path` below the value: field names and list positions, the value's own name excluded."""
        formats = self._root_formats
        concept = self._root_concept
        field_names: list[str] = []
        for segment in path:
            if isinstance(segment, int):
                # An item of a plural site is judged as the site's value standing alone.
                continue
            field_names.append(segment)
            field = self._declared_field(concept=concept, field_name=segment) if concept is not None else None
            if field is None or concept is None:
                formats = None
                concept = None
                continue
            formats, concept = self._field_site(field=field, declaring_concept=concept)
        return FileFormatSite(formats=formats, mime_type_path=".".join([*field_names, MIME_TYPE_SEGMENT]))

    def _field_site(self, *, field: ConceptStructureBlueprint, declaring_concept: Concept) -> tuple[list[str] | None, Concept | None]:
        """The effective formats of a field and the concept its value, or each of its items, is."""
        held_ref: str | None
        match field.type:
            case ConceptStructureBlueprintFieldType.CONCEPT:
                held_ref = field.concept_ref
            case ConceptStructureBlueprintFieldType.LIST:
                held_ref = field.item_concept_ref
            case (
                ConceptStructureBlueprintFieldType.TEXT
                | ConceptStructureBlueprintFieldType.INTEGER
                | ConceptStructureBlueprintFieldType.NUMBER
                | ConceptStructureBlueprintFieldType.BOOLEAN
                | ConceptStructureBlueprintFieldType.DATE
                | ConceptStructureBlueprintFieldType.DATETIME
                | ConceptStructureBlueprintFieldType.TIME
                | ConceptStructureBlueprintFieldType.DICT
                | None
            ):
                held_ref = None
        if held_ref is None:
            return None, None
        held_concept = self._concept_named(concept_ref=held_ref, from_domain=declaring_concept.domain_code)
        concept_formats = held_concept.meaning_facts.file_formats if held_concept is not None and held_concept.meaning_facts is not None else None
        # A field's own list replaces its concept's whole; a `list` field states none, its items taking their concept's.
        return (field.file_formats if field.file_formats is not None else concept_formats), held_concept

    def _declared_field(self, *, concept: Concept, field_name: str) -> ConceptStructureBlueprint | None:
        """The field a concept declares, or inherits along `refines` from a concept declaring a structure."""
        current: Concept | None = concept
        for _ in range(MAX_REFINEMENT_WALK):
            if current is None:
                return None
            if current.declared_structure is not None:
                return current.declared_structure.get(field_name)
            if current.refines is None:
                return None
            current = self._concept_named(concept_ref=current.refines, from_domain=current.domain_code)
        return None

    def _concept_named(self, *, concept_ref: str, from_domain: str) -> Concept | None:
        key = library_key_of_concept_ref(concept_ref=concept_ref, from_domain=from_domain)
        if key is None:
            return None
        return self._lookup(key)


def input_file_format_sites(*, input_specs: InputStuffSpecs, lookup: ConceptLookup) -> dict[str, FileFormatSites]:
    """The file-format sites of each input slot of a pipe, by slot name: the slot's effective formats, then its concept's
    structure for the files its fields hold.
    """
    return {
        slot_name: FileFormatSites(root_formats=stuff_spec.file_formats, root_concept=stuff_spec.concept, lookup=lookup)
        for slot_name, stuff_spec in input_specs.root.items()
    }


def deciding_media_type(
    *, content: FileContent, head: bytes | None, read_media_type: str | None, declared_mime_type: str | None, file_name: str | None
) -> str | None:
    """The media type a read file is judged on against its site's file formats (spec: mthds-format.md, "File Formats").

    In order: the type the read reports when it is usable, which a data URL's header is; else what the bytes identify, a
    recording read by the audio sniffer first, a bare zip narrowed by the declaration or the name as identification does;
    else the declared type, as written. `None`, unknown, when none of them gives a usable type: `application/octet-stream`
    never is one. The declaration is read as written, never as the container an audio codec's name maps to: identification
    reads a declared `audio/opus` as `audio/ogg`, a format check reads it as no format.

    Args:
        content: The file, whose class says whether it is a recording.
        head: The file's first bytes, as read.
        read_media_type: The type the read itself reports, such as a data URL's header, `None` when it reports none.
        declared_mime_type: The type the value declares, as written, reduced to its bare type.
        file_name: The file's name, which narrows a bare zip.

    Returns:
        The deciding media type, `None` when the file is of unknown type.
    """
    if not is_unknown_media_type(media_type=read_media_type):
        return read_media_type
    found: str | None = None
    if head and isinstance(content, AudioContent):
        found = sniff_audio_mime_type(head=head)
    if found is None:
        found = identify_mime_type(head=head, declared_mime_type=declared_mime_type, file_name=file_name)
    if is_unknown_media_type(media_type=found):
        return None
    return found
