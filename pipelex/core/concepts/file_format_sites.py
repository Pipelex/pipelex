"""Where the files of a value sit, and the file formats each of them may be (spec: mthds-format.md, "File Formats").

A value of a file-valued concept is a file, and so is each item of a plural one. A structured value holds a file in a field
typed by a file-valued concept, or in each item of a `list` field whose items are. Each of those sites has its effective
file formats: an input slot's or an output's own list, else its concept's; a field's own list, else the concept it holds.
A value walks down to a file by a path of field names and list positions, and the site a file sits at is found by
walking the same path down the site's file fields, which the library resolved when it loaded the concepts, each in the
namespace of the concept declaring the field (`pipelex.core.concepts.file_format_fields`).

A failing file is named by the dotted path from the checked value to its `mime_type`: `mime_type` when the value is the
file, an item of a plural value included, and the field names leading to it followed by `mime_type` otherwise, such as
`contract.mime_type`. A list position adds no segment.

A field the site's tree does not hold has no formats, and a file there is checked against none.
"""

from collections.abc import Mapping, Sequence
from typing import NamedTuple, Self

from pipelex.core.concepts.concept import Concept
from pipelex.core.concepts.file_format_fields import FileFormatField
from pipelex.core.pipes.inputs.input_stuff_specs import InputStuffSpecs
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.file_content import FileContent
from pipelex.tools.misc.audio_file_types import sniff_audio_mime_type
from pipelex.tools.misc.filetype_utils import ZIP_MIME_TYPE, identify_mime_type, is_bare_zip, is_unknown_media_type, mime_type_of_file_name

MIME_TYPE_SEGMENT = "mime_type"
"""The member of a file value its media type rides, the last segment of a failing file's path."""


class FileFormatSite(NamedTuple):
    """The file formats a file at one site may be, and the path that names the file's media type."""

    formats: list[str] | None
    """The site's effective file formats, `None` when it has none, which checks nothing."""
    mime_type_path: str
    """The dotted path from the checked value to the file's `mime_type`: `mime_type`, or `contract.mime_type`."""


class FileFormatSites:
    """The file-format sites of one value: an input slot's, or a pipe's output.

    Args:
        root_formats: The effective file formats of the value itself: the slot's own list, else its concept's.
        root_fields: The fields of the value's structured concept that lead to a file with formats.
    """

    def __init__(self, *, root_formats: Sequence[str] | None, root_fields: Mapping[str, FileFormatField] | None) -> None:
        self._root_formats = list(root_formats) if root_formats is not None else None
        self._root_fields = root_fields

    @classmethod
    def make_from_stuff_spec(cls, *, stuff_spec: StuffSpec) -> Self:
        """The sites of a value of an input slot or an output, as the pipe's build resolved them."""
        return cls(root_formats=stuff_spec.file_formats, root_fields=stuff_spec.file_format_fields)

    @classmethod
    def make_from_concept(cls, *, concept: Concept) -> Self:
        """The sites of a value of a concept, as its library's load resolved them: its effective formats and file fields."""
        root_formats = concept.meaning_facts.file_formats if concept.meaning_facts is not None else None
        return cls(root_formats=root_formats, root_fields=concept.file_format_fields)

    @property
    def is_empty(self) -> bool:
        """Whether no file of the value has formats, so a check has nothing to judge."""
        return self._root_formats is None and not self._root_fields

    def site_at(self, *, path: Sequence[str | int]) -> FileFormatSite:
        """The site of the file at `path` below the value: field names and list positions, the value's own name excluded."""
        formats = self._root_formats
        fields = self._root_fields
        field_names: list[str] = []
        for segment in path:
            if isinstance(segment, int):
                # An item of a plural site is judged as the site's value standing alone.
                continue
            field_names.append(segment)
            node = fields.get(segment) if fields is not None else None
            formats = node.formats if node is not None else None
            fields = node.fields if node is not None else None
        return FileFormatSite(formats=formats, mime_type_path=".".join([*field_names, MIME_TYPE_SEGMENT]))


FILE_LIST_ITEM_SEGMENT = "[]"
"""The segment a path from an entry input takes for every item of a list, where a file's own path holds its position."""


UNTRACKED_LIST: tuple[str, ...] = ("[untracked]",)
"""The path a receiver records for a batch over a list the setup cannot follow: whether it holds an item is unknown."""


class FileFormatReceiver(NamedTuple):
    """A step's input slot that receives a run input's value, or a part of it, with that slot's file-format sites.

    A file the run's setup reads is in the run's hands from then on, and each step slot it reaches may narrow the formats
    the entry slot takes: a check at setup judges it against each slot certain to receive it, so a file a later step's
    slot refuses fails before the run, as the entry slot's refusal does, rather than in the middle of the run.
    """

    consumed_path: tuple[str, ...]
    """The path from the entry input of what the slot receives: `("claim",)`, `("cases", "[]", "contract")`."""
    sites: FileFormatSites
    """The receiving slot's file-format sites."""
    pipe_code: str
    """The step whose slot receives the value, which a refusal names."""
    batched_lists: tuple[tuple[str, ...], ...] = ()
    """The entry paths of the lists the batches enclosing the step iterate over, `("cases",)` or `("cases", "[]", "files")`:
    the step runs only when each holds an item, so a file it receives, a value every branch shares included, is judged
    against its slot only then. A list the setup cannot follow, which an earlier step produced, is `UNTRACKED_LIST`, and the
    step is not judged at setup."""

    def site_for(self, *, file_input_path: Sequence[str | int]) -> FileFormatSite | None:
        """The receiving slot's site of the file at `file_input_path`, the entry input's name first; `None` when the
        slot does not receive that file.
        """
        normalized_path = tuple(FILE_LIST_ITEM_SEGMENT if isinstance(segment, int) else segment for segment in file_input_path)
        if normalized_path[: len(self.consumed_path)] != self.consumed_path:
            return None
        return self.sites.site_at(path=file_input_path[len(self.consumed_path) :])


def input_file_format_sites(*, input_specs: InputStuffSpecs) -> dict[str, FileFormatSites]:
    """The file-format sites of each input slot of a pipe that has any, by slot name."""
    sites = {slot_name: FileFormatSites.make_from_stuff_spec(stuff_spec=stuff_spec) for slot_name, stuff_spec in input_specs.root.items()}
    return {slot_name: slot_sites for slot_name, slot_sites in sites.items() if not slot_sites.is_empty}


def deciding_media_type(
    *,
    content: FileContent,
    head: bytes | None,
    read_media_type: str | None,
    declared_mime_type: str | None,
    recorded_media_type: str | None = None,
    file_name: str | None,
) -> str | None:
    """The media type a read file is judged on against its site's file formats (spec: mthds-format.md, "File Formats").

    In order: the type the read learns when it is usable, which a data URL's header and an http(s) response's
    `Content-Type` are; else what the bytes identify, a recording read by the audio sniffer first, a bare zip narrowed by
    a declaration or the name as identification does; else the type the value declares, as written; else the type a
    stored object's provider recorded for it; else the type the file's name implies by its extension. `None`, unknown,
    when none of them gives a usable type: a type that says only "bytes", `application/octet-stream` or S3's
    `binary/octet-stream`, never is one (`is_unknown_media_type`). The declaration is read as written,
    never as the container an audio codec's name maps to: identification reads a declared `audio/opus` as `audio/ogg`, a
    format check reads it as no format.

    A stored object's recorded type ranks as a declaration, below the bytes. Whoever stored the object wrote it from what
    they declared: the engine records a produced file under the type its producer declared, and a run's relocated input
    under the type it identified, and the hosted plane records an upload under the type its name implies. Reading it back
    learns nothing about the bytes, so it never outranks them: JPEG bytes stored as `image/png` are a `jpeg`.

    A bare zip whose type nothing narrows stays a zip: a name or a declaration naming an unrelated format, a `report.pdf`,
    never upgrades a container the bytes identify, only an Office type narrows it.

    The standard's precedence names the read's type, the bytes and the declaration, and says nothing of the name. A text
    file, a `notes.md`, a `data.csv` or a `logo.svg`, has bytes that identify nothing, so a file given with no declared
    type would be of unknown type and refused by every site listing its format. Pipelex reads the name's extension as
    the last resort before unknown: it decides only when the read, the bytes and the declarations all leave the type
    unknown.

    Args:
        content: The file, whose class says whether it is a recording.
        head: The file's first bytes, as read.
        read_media_type: The type the read itself learns, such as a data URL's header or an http(s) response's
            `Content-Type`, `None` when it learns none.
        declared_mime_type: The type the value declares, as written, reduced to its bare type.
        recorded_media_type: The type a stored object's provider recorded for it, ranked as a declaration after the
            value's own.
        file_name: The file's name, which narrows a bare zip and is the last resort (`file_name_of`).

    Returns:
        The deciding media type, `None` when the file is of unknown type.
    """
    if not is_unknown_media_type(media_type=read_media_type):
        return read_media_type
    declared = declared_mime_type if not is_unknown_media_type(media_type=declared_mime_type) else recorded_media_type
    found: str | None = None
    if head and isinstance(content, AudioContent):
        found = sniff_audio_mime_type(head=head)
    if found is None:
        found = identify_mime_type(head=head, declared_mime_type=declared, file_name=file_name)
    if not is_unknown_media_type(media_type=found):
        return found
    if head and is_bare_zip(head=head):
        # The bytes are a container that nothing narrowed: the name does not make it another format.
        return ZIP_MIME_TYPE
    if not is_unknown_media_type(media_type=recorded_media_type):
        return recorded_media_type
    named = mime_type_of_file_name(file_name=file_name) if file_name else None
    if not is_unknown_media_type(media_type=named):
        return named
    return None
