import copy
import tempfile
from collections.abc import Iterable, Mapping
from operator import attrgetter
from pathlib import Path
from typing import Any, NamedTuple, Self, cast

from mthds.protocol.absence import AbsenceDocument
from mthds.protocol.problem.registry import CoreCode
from mthds.protocol.working_memory import WorkingMemoryAbstract
from pydantic import Field, PrivateAttr, field_serializer, model_validator
from typing_extensions import override

from pipelex import log, pretty_print
from pipelex.core.memory.absence import AbsenceRecord
from pipelex.core.memory.exceptions import (
    WorkingMemoryConsistencyError,
    WorkingMemoryFileNotHandedOverError,
    WorkingMemoryNewFileError,
    WorkingMemoryStuffAttributeNotFoundError,
    WorkingMemoryStuffNotFoundError,
    WorkingMemoryTypeError,
)
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.choice_content import ChoiceContent
from pipelex.core.stuffs.composite_content import CompositeContent
from pipelex.core.stuffs.date_content import DateContent
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.file_content import FileContent
from pipelex.core.stuffs.gap_content import GapContent
from pipelex.core.stuffs.html_content import HtmlContent
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.markdown_content import MarkdownContent
from pipelex.core.stuffs.mermaid_content import MermaidContent
from pipelex.core.stuffs.number_content import NumberContent
from pipelex.core.stuffs.rating_content import RatingContent
from pipelex.core.stuffs.repeated_values import ensure_repeats_within_limits
from pipelex.core.stuffs.stuff import Stuff
from pipelex.core.stuffs.stuff_artefact import StuffArtefact
from pipelex.core.stuffs.stuff_content import StuffContent, StuffContentType
from pipelex.core.stuffs.text_and_images_content import TextAndImagesContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.core.stuffs.transcript_content import TranscriptContent
from pipelex.core.stuffs.yes_no_content import YesNoContent
from pipelex.system.entry_file_reads import entry_file_url_digest
from pipelex.tools.misc.context_provider_abstract import ContextProviderAbstract
from pipelex.tools.misc.produced_file_name import MAX_FILE_NAME_BYTES, clean_rendered_name
from pipelex.tools.misc.string_utils import find_private_path_segment

MAIN_STUFF_NAME = "main_stuff"
BATCH_ITEM_STUFF_NAME = "BATCH_ITEM"
# The prefix of the private name a PipeSequence binds a dotted `batch_over`'s list under: underscore-led, so no template or
# input reads it, and never a param's, so working memory holds it like any stuff. The prefix is the runtime's alone: a nested
# sequence binds in its caller's working memory, so validation refuses any name an author writes taking it, a stored name by
# holding it to the plain input-name form (`check_stored_name`) and a plain `batch_over` by name (`check_name_is_not_reserved`),
# and a caller's value is never overwritten by a list a sequence it calls binds. This one constant spells the prefix for the
# name `make_private_binding_name` generates, the params exemption below, and those refusals.
PRIVATE_BINDING_NAME_PREFIX = "_bound_"
PRETTY_PRINT_MAX_LENGTH = 1000
TEST_DUMMY_NAME = "dummy_result"
# What working memory logs when a name is bound anew to a different stuff. A sequence may rebind a name on purpose, so the
# line is a DEBUG one; a test watching for an unexpected replacement reads it by this constant.
STUFF_REPLACED_MESSAGE = "A name already in working memory is bound to a different stuff, which replaces the one it held"

StuffDict = dict[str, Stuff]
StuffArtefactDict = dict[str, StuffArtefact]


def _is_reserved_for_params(*, name: str) -> bool:
    """Whether a stuff name takes the underscore that marks params, which a private binding name carries by design."""
    return name.startswith("_") and name != BATCH_ITEM_STUFF_NAME and not name.startswith(PRIVATE_BINDING_NAME_PREFIX)


def _failure_key(*, origin: AbsenceRecord) -> str:
    """What tells one failure from another: the text of the record it was written as, which a dump and a copy keep."""
    return origin.model_dump_json()


class WorkingMemorySnapshot(NamedTuple):
    """What a working memory held at one moment: its names and a copy of the value of each, which a later change in place never reaches.

    `copied_root` holds the values `root` was copied from, by the same names.
    """

    root: StuffDict
    copied_root: StuffDict
    aliases: dict[str, str]
    absences: dict[str, AbsenceRecord]


class KeptList(NamedTuple):
    """A list with gaps set aside while a pipe reads it without them: its name, whether the name is an alias, which stored no
    value of its own before, and the aliases of the name that store the list with its gaps meanwhile.
    """

    name: str
    stuff: Stuff
    is_alias: bool
    storing_aliases: list[str]


class WorkingMemory(WorkingMemoryAbstract[Stuff], ContextProviderAbstract):
    root: StuffDict = Field(default_factory=dict)
    # Each alias and the name it reads. An alias found in `root` too is still one: it reads the value stored there for as long
    # as a pipe reads its target, a list with gaps, without them (`hand_over_without_gaps`).
    aliases: dict[str, str] = Field(default_factory=dict)
    # The absence ledger (D2): recorded facts that a named slot holds no value, with provenance.
    # A name may carry both a value and a record (D4 plural normalization note); the value wins
    # for consumers — records are consulted only when no Stuff is present, and enumerated whole
    # by the run report.
    absences: dict[str, AbsenceRecord] = Field(default_factory=dict)
    # The local copies of the files handed to the function this memory is given to, by the digest of their URL. They belong
    # to one call, so they sit on that call's own view of the memory (`with_file_paths`) and never travel in a dump. None on
    # every other memory.
    _file_paths: dict[str, Path] | None = PrivateAttr(default=None)
    # The directory where the function this memory is given to writes the files it returns (`new_file_path`). It belongs
    # to one call, as the paths above do, and is None on every other memory.
    _returned_files_directory: Path | None = PrivateAttr(default=None)
    # The place of each failure an absence recorded here started with, in the order this memory met them, by the failure's key
    # (`_failure_key`). The ledger alone cannot tell that order once a value took the name of the first record of a failure.
    # Every copy carries it and no dump does: a memory read back takes the order of its ledger.
    _failure_places: dict[str, int] = PrivateAttr(default_factory=dict[str, int])

    @override
    def model_post_init(self, _context: Any) -> None:
        for record in self.absences.values():
            self._note_failure(record=record)

    @field_serializer("absences", mode="plain")
    def write_absences(self, absences: dict[str, AbsenceRecord]) -> dict[str, AbsenceDocument]:
        """Write each recorded absence as the standard's absence document, the form it has wherever an absence is written."""
        return {name: AbsenceDocument.model_validate(record.as_document()) for name, record in absences.items()}

    @model_validator(mode="after")
    def validate_stuff_names(self) -> Self:
        for key, stuff in self.root.items():
            if _is_reserved_for_params(name=key):
                log.warning("A stuff name starts with an underscore, which is reserved for params", fields={"stuff_name": key})

            if not stuff.stuff_name:
                self.root[key].stuff_name = key
            elif key not in {MAIN_STUFF_NAME, stuff.stuff_name}:
                # Nothing for a user to act on: the key is the name the stuff is read by.
                log.debug(f"Stuff name '{stuff.stuff_name}' does not match the key '{key}'")
            elif key == MAIN_STUFF_NAME and _is_reserved_for_params(name=stuff.stuff_name):
                # A stuff stored under its own name was warned about by its key, above; the main stuff's own name is the one left.
                log.warning("A stuff name starts with an underscore, which is reserved for params", fields={"stuff_name": stuff.stuff_name})

        return self

    def pretty_print_summary(self):
        for stuff in self.root.values():
            content = stuff.content.rendered_plain()
            if len(content) > PRETTY_PRINT_MAX_LENGTH:
                content = content[:PRETTY_PRINT_MAX_LENGTH] + "..."
            pretty_print(content, title=f"{stuff.stuff_name} ({stuff.concept.code})")

    def take_snapshot(self) -> WorkingMemorySnapshot:
        """What this memory holds now, for `restore_snapshot` to put back.

        The values are copied, since a function reads the memory's own objects and may change one in place before it fails. They
        are copied together, so a stuff held under two names stays one object. An absence record never changes.
        """
        return WorkingMemorySnapshot(
            root=copy.deepcopy(self.root), copied_root=dict(self.root), aliases=dict(self.aliases), absences=dict(self.absences)
        )

    def restore_snapshot(self, snapshot: WorkingMemorySnapshot) -> None:
        """Put back, in place, what this memory held when the snapshot was taken: every name written since is gone or rebound.

        In place, since the memory is shared by the run's controllers, which go on reading this very object.
        """
        self.root.clear()
        self.root.update(snapshot.root)
        self.aliases.clear()
        self.aliases.update(snapshot.aliases)
        self.absences.clear()
        self.absences.update(snapshot.absences)

    def make_deep_copy(self) -> Self:
        return self.model_copy(deep=True)

    def make_deep_copy_of(self, *, names: Iterable[str], absent_names: Mapping[str, AbsenceRecord] | None = None) -> Self:
        """A deep copy of the part of this memory the given names reach, and of nothing else.

        Each name brings the stuff stored under it, or, for an alias, the alias with the stuff it targets, and the absence
        recorded under it or under its alias's target. A name this memory does not hold brings nothing. The copy costs in
        proportion to what the names reach, not to the whole memory: a `PipeBatch` branch starts with a copy of only what its
        branch pipe reads, never with one of the whole batched list.

        The absences the copy holds are written in the order of the failures they start with, those starting with none first, so
        that a copy dumped and read back finds the same failure to be the latest as this one does. Only the places of those
        failures come with them: a batch of many items that fail would otherwise carry every item's failure into each later item.

        Args:
            names: The names to carry into the copy.
            absent_names: Names to hold an absence in the copy, whatever this memory holds there, such as the item of a batch
                whose slot in the batched list is a gap. Written after the others, so the failure of one is met last.

        Returns:
            A new working memory holding its own deep copy of what the names reach.
        """
        root: StuffDict = {}
        aliases: dict[str, str] = {}
        absences: dict[str, AbsenceRecord] = {}
        for name in sorted(names):
            named_stuff = self.root.get(name)
            if named_stuff is not None:
                root[name] = named_stuff
            if (record := self.absences.get(name)) is not None:
                absences[name] = record
            target = self.aliases.get(name)
            if target is None:
                continue
            aliases[name] = target
            target_stuff = self.root.get(target)
            if target_stuff is not None:
                root[target] = target_stuff
            if (target_record := self.absences.get(target)) is not None:
                absences[target] = target_record
        for name in absent_names or {}:
            # Nothing stays under a name that holds an absence, whose readers would find it first. An alias of the name reads the
            # absence, as it reads the item in the run of an item that exists, and then whatever the run writes under the name.
            aliases.pop(name, None)
            for replaced_name in [name, *(alias for alias, target in aliases.items() if target == name)]:
                root.pop(replaced_name, None)
        # A shallow copy holding only the parent's own objects for those names, built without validation, then deep-copied as
        # one: the copy is the caller's alone, and a stuff reached under two names stays one object in it, as it was here.
        partial_copy = self.model_copy(update={"root": root, "aliases": aliases, "absences": {}})
        # Replaced before the deep copy, which would copy every place this memory holds.
        partial_copy._failure_places = {}  # ruff: ignore[private-member-access] - the copy is this class's own
        memory_copy = partial_copy.model_copy(deep=True)
        # A record never changes, so the copy shares it.
        for name, record in sorted(absences.items(), key=lambda named_record: self._place_of_failure(record=named_record[1])):
            memory_copy.write_absence(name=name, record=record)
        for name, record in (absent_names or {}).items():
            memory_copy.write_absence(name=name, record=record)
        return memory_copy

    def _place_of_failure(self, *, record: AbsenceRecord) -> int:
        """The place of the failure the record starts with among those this memory met, 0 when it starts with none."""
        origin = record.origin()
        return self._failure_places[_failure_key(origin=origin)] if origin.problem is not None else 0

    def with_file_paths(self, *, file_paths: Mapping[str, Path]) -> Self:
        """This memory as one function call sees it: the same stuffs, aliases and absences, with the call's files beside them.

        The view shares everything this memory holds, so what the function reads, changes or returns is what it would
        be with this memory itself. Only the paths are its own, so two calls running at once on one memory never see
        each other's files, and this memory never names a file that is deleted with its call.

        Args:
            file_paths: The local copy of each file handed to the call, by the digest of its URL (`entry_file_url_digest`).

        Returns:
            The call's view of this memory.
        """
        call_memory = self.model_copy()
        call_memory._file_paths = dict(file_paths)  # ruff: ignore[private-member-access] - the view is this class's own
        return call_memory

    def file_path(self, content: FileContent) -> Path:
        """The path of a local copy of a document, an image or an audio file, for a `PipeFunc`'s function to open.

        The step hands its function every file of the inputs it declares, nested ones included: an item of a list, a
        field of a structured concept, an image of a page. The copy keeps the file's name and its extension when it has
        them. It is temporary: it is deleted once the call ends, so the function reads it and never returns its path, and
        changing it changes nothing of the original.

        Args:
            content: The content, as the function reads it from one of the step's declared inputs.

        Returns:
            The path of the copy, readable until the function returns.

        Raises:
            WorkingMemoryFileNotHandedOverError: The file was not handed to the function: no declared input of the step
                holds it, or this memory was not given to a function by a `PipeFunc` step.
        """
        kind = type(content).__name__
        if self._file_paths is None:
            msg = (
                f"This working memory was handed no files, so it has no local copy of the file of this {kind}: "
                "what runs a PipeFunc step hands the files of its declared inputs to its function, for the duration of the call."
            )
            raise WorkingMemoryFileNotHandedOverError(msg)
        path = self._file_paths.get(entry_file_url_digest(url=content.url))
        if path is None:
            msg = (
                f"The file of this {kind} is in none of the inputs the PipeFunc step declares, and a function is handed "
                "only the files of those inputs. Declare the input that holds it in the step's `inputs`."
            )
            raise WorkingMemoryFileNotHandedOverError(msg)
        return path

    def with_returned_files_directory(self, *, directory: Path) -> Self:
        """This memory as one function call sees it, with the directory where the function writes the files it returns.

        Like `with_file_paths`, the view shares everything this memory holds, and only the directory is its own.

        Args:
            directory: An existing directory of the call's own, which the code running the call reads once the function
                has returned, and deletes.

        Returns:
            The call's view of this memory.
        """
        call_memory = self.model_copy()
        call_memory._returned_files_directory = directory  # ruff: ignore[private-member-access] - the view is this class's own
        return call_memory

    def new_file_path(self, *, name: str) -> Path:
        """The path where a `PipeFunc`'s function writes a file it returns, under the name the file will be known by.

        The function writes the file there, then returns a document or an image whose `url` is that path, such as
        `DocumentContent(url=str(path))`. Once the function has returned, the file is checked and stored with the run's
        other files, and the content returned carries its stored address instead. Each call gives a new path, in a
        directory of its own, so two files of one name never meet. The file is deleted with the call, so a path never
        outlives it.

        Args:
            name: The file's name, such as `filled.xlsx`: a plain name, never a path. Its extension must agree with what
                the function writes, and it is added from the file's bytes when the name has none. Characters a file
                system refuses become hyphens.

        Returns:
            A path in a directory of the call's own, where no file exists yet.

        Raises:
            WorkingMemoryNewFileError: This memory was not given to a function by a `PipeFunc` step, or the name holds a
                path or nothing usable.
        """
        if self._returned_files_directory is None:
            msg = (
                "This working memory has no place for the files a function returns: what runs a PipeFunc step gives its "
                "function one, for the duration of the call."
            )
            raise WorkingMemoryNewFileError(msg)
        if "/" in name or "\\" in name:
            msg = "The name of a file a function returns is a plain file name, such as 'filled.xlsx', never a path"
            raise WorkingMemoryNewFileError(msg)
        cleaned_name = clean_rendered_name(rendered=name)
        if not cleaned_name or len(cleaned_name.encode("utf-8")) > MAX_FILE_NAME_BYTES:
            msg = f"The name of a file a function returns holds between 1 and {MAX_FILE_NAME_BYTES} bytes of usable characters"
            raise WorkingMemoryNewFileError(msg)
        file_directory = Path(tempfile.mkdtemp(dir=self._returned_files_directory))
        return file_directory / cleaned_name

    def get_optional_stuff(self, name: str) -> Stuff | None:
        if named_stuff := self.root.get(name):
            return named_stuff
        if alias := self.aliases.get(name):
            return self.root.get(alias)
        return None

    def get_optional_main_stuff(self) -> Stuff | None:
        return self.get_optional_stuff(name=MAIN_STUFF_NAME)

    def get_main_stuff(self) -> Stuff:
        return self.get_stuff(name=MAIN_STUFF_NAME)

    def get_stuff(self, name: str) -> Stuff:
        if named_stuff := self.root.get(name):
            return named_stuff
        if alias := self.aliases.get(name):
            stuff = self.root.get(alias)
            if stuff is None:
                raise WorkingMemoryStuffNotFoundError(
                    variable_name=alias,
                    message=f"Alias '{alias}' points to a non-existent stuff '{name}'",
                )
            return stuff
        raise WorkingMemoryStuffNotFoundError(
            variable_name=name,
            message=f"Stuff '{name}' not found in working memory, valid keys are: {self.list_keys()}",
        )

    def record_absence(self, record: AbsenceRecord) -> None:
        """Write a ledger NOTE: the record is keyed by variable name, any value under that name
        is left in place (and wins in `resolve_stuff`). This is the observability-note arm (e.g.
        the D4 plural empty-list note); an absence that RESOLVES a slot goes through
        `record_resolved_absence` instead.
        """
        self.write_absence(name=record.variable_name, record=record)

    def write_absence(self, *, name: str, record: AbsenceRecord) -> None:
        """Write a record in the ledger under this name, and note the failure it starts with when this memory had not met it.

        Every write of a record goes through here. The other methods say what becomes of a value under the same name.
        """
        # Taken out first, so that the ledger ends with the last record written: a memory read back has its order alone.
        self.absences.pop(name, None)
        self.absences[name] = record
        self._note_failure(record=record)

    def note_new_failure(self, *, record: AbsenceRecord) -> None:
        """Note that the failure this record holds happened just now, so that it is the latest even when an equal one was met before.

        Only what makes the record of a failure calls it. A record written again, under another name or on the way back from a
        branch, tells of a failure this memory may have met long before. A record that holds no failure changes nothing.
        """
        if record.problem is not None:
            self._failure_places.pop(_failure_key(origin=record), None)
            self._note_failure(record=record)

    def _note_failure(self, *, record: AbsenceRecord) -> None:
        origin = record.origin()
        if origin.problem is None:
            return
        # The last place written is the highest, since a failure noted anew is taken out first.
        next_place = next(reversed(self._failure_places.values()), 0) + 1
        self._failure_places.setdefault(_failure_key(origin=origin), next_place)

    def latest_failure_among(self, *, names: Iterable[str]) -> AbsenceRecord | None:
        """Among the absences recorded under these names, the one whose chain starts with the latest failure; `None` when none does.

        The failure decides, not the record: a step skipped just now for a value missing since long before gives a new record of
        an old failure.
        """
        records = [record for name in names if (record := self.get_optional_absence(name)) is not None and record.origin().problem is not None]
        if not records:
            return None
        return max(records, key=lambda record: self._place_of_failure(record=record))

    def record_resolved_absence(self, record: AbsenceRecord) -> None:
        """Record an absence as the slot's RESOLUTION: a stale value (or alias) under the same
        name is removed so it cannot outrank the fresh absence — the mirror of `set_stuff`'s
        value-supersedes-record invariant.
        """
        self.remove_stuff(name=record.variable_name)
        self.remove_alias(alias=record.variable_name)
        self.record_absence(record)

    def get_optional_absence(self, name: str) -> AbsenceRecord | None:
        """Alias-aware, mirroring `get_optional_stuff`: an alias to a resolved-absent slot must
        surface the record, not degrade to a hard miss.
        """
        if record := self.absences.get(name):
            return record
        if alias := self.aliases.get(name):
            return self.absences.get(alias)
        return None

    def record_new_main_absence(self, record: AbsenceRecord) -> None:
        """Record a pipe-output absence as the resolved main result.

        Marks both the named slot and the main-stuff position, and removes any stale value under
        either name so a previous output cannot masquerade as this pipe's. Other names stay
        untouched — memory is otherwise unchanged.
        """
        self.remove_main_stuff()
        self.remove_alias_to_main_stuff()
        self.record_resolved_absence(record)
        self.write_absence(name=MAIN_STUFF_NAME, record=record)

    def resolve_stuff(self, name: str) -> Stuff | AbsenceRecord:
        """Tri-state resolved accessor for post-run reads: a value or a recorded absence.

        A present Stuff wins over a ledger note under the same name. A slot with neither a value
        nor a record is a hard miss — never produced, which is a bug, not an absence.
        """
        if stuff := self.get_optional_stuff(name=name):
            return stuff
        if record := self.get_optional_absence(name=name):
            return record
        raise WorkingMemoryStuffNotFoundError(
            variable_name=name,
            message=(
                f"Stuff '{name}' not found in working memory and no absence is recorded for it. "
                f"Valid keys are: {self.list_keys()}; recorded absences: {list(self.absences.keys())}"
            ),
        )

    def resolve_main_stuff(self) -> Stuff | AbsenceRecord:
        return self.resolve_stuff(name=MAIN_STUFF_NAME)

    def list_missing_names(self, names: set[str]) -> list[str]:
        """The names (sorted) that hold neither a value nor a recorded absence — genuine misses.

        The shared miss-gate check for controllers: a recorded absence is not a miss (the
        consuming pipe's own gate applies the trichotomy — skip / run / force).
        """
        return [name for name in sorted(names) if self.get_optional_stuff(name=name) is None and self.get_optional_absence(name=name) is None]

    def get_stuffs(self, names: set[str]) -> list[Stuff]:
        the_stuffs: list[Stuff] = []
        for name in names:
            the_stuffs.append(self.get_stuff(name=name))
        return the_stuffs

    def get_existing_stuffs(self, names: set[str]) -> list[Stuff]:
        the_stuffs: list[Stuff] = []
        for name in names:
            if stuff := self.get_optional_stuff(name=name):
                the_stuffs.append(stuff)
        return the_stuffs

    def is_stuff_code_used(self, stuff_code: str) -> bool:
        return any(stuff.concept.code == stuff_code for stuff in self.root.values())

    def remove_stuff(self, name: str):
        self.root.pop(name, None)
        self._clear_values_stored_by(aliases=self.get_aliases_for(name))

    def remove_main_stuff(self):
        self.remove_stuff(name=MAIN_STUFF_NAME)

    def set_stuff(self, *, name: str, stuff: Stuff):
        # A name given a value of its own is no longer an alias, and its aliases read that value.
        self.aliases.pop(name, None)
        self._clear_values_stored_by(aliases=self.get_aliases_for(name))
        self.root[name] = stuff
        # A value written under a name supersedes its absence record.
        self.absences.pop(name, None)

    def is_stuff_exists(self, name: str) -> bool:
        return name in self.root or name in self.aliases

    def add_new_stuff(self, *, name: str, stuff: Stuff, aliases: list[str] | None = None):
        # TODO: Add unit tests for this method
        if self.is_stuff_code_used(stuff_code=stuff.stuff_code):
            msg = f"Stuff code '{stuff.stuff_code}' is already used by another stuff"
            raise WorkingMemoryConsistencyError(msg)
        # An alias of an absent name holds nothing yet, so it is written like a new name.
        if existing_stuff := self.get_optional_stuff(name=name):
            if existing_stuff == stuff and name != TEST_DUMMY_NAME:
                log.debug("A stuff is added under a name it is already bound to, so working memory is unchanged", fields={"stuff_name": name})
                return
            elif name != TEST_DUMMY_NAME:
                log.debug(STUFF_REPLACED_MESSAGE, fields={"stuff_name": name})

        # it's a new stuff
        self.set_stuff(name=name, stuff=stuff)
        if aliases:
            for alias in aliases:
                self.set_alias(alias, target=name)

    def set_new_main_stuff(self, stuff: Stuff, *, name: str | None = None):
        # TODO: Add unit tests for this method
        # A real main output supersedes any positional main-stuff absence record; named-slot
        # records for other variables stay (they remain genuinely absent).
        self.absences.pop(MAIN_STUFF_NAME, None)
        # A result named `main_stuff` is the main stuff itself: written under its own name, never as an alias to itself.
        if name and name != MAIN_STUFF_NAME:
            self.remove_main_stuff()
            self.add_new_stuff(name=name, stuff=stuff, aliases=[MAIN_STUFF_NAME])
        else:
            self.remove_alias_to_main_stuff()
            self.set_stuff(name=MAIN_STUFF_NAME, stuff=stuff)

    def replace_main_content(self, *, content: StuffContent) -> None:
        """Give the main stuff another content, under the name it is stored under and with its code.

        The stuff itself is replaced rather than changed, so the same stuff stored under another name keeps its content.
        """
        stored_name = MAIN_STUFF_NAME if MAIN_STUFF_NAME in self.root else self.aliases.get(MAIN_STUFF_NAME, MAIN_STUFF_NAME)
        main_stuff = self.get_main_stuff()
        self.root[stored_name] = main_stuff.model_copy(update={"content": content})

    def hand_over_without_gaps(self, *, names: Iterable[str]) -> list[KeptList]:
        """Put, under each of these names holding a list with gaps, the list of the items that exist, for one pipe to read.

        Args:
            names: The inputs the pipe declares `X[]`, a list whose missing items it does not see.

        Returns:
            What was taken out, for `take_back_with_gaps` to put back once the pipe has run.
        """
        kept_lists: list[KeptList] = []
        for name in names:
            stuff = self.get_optional_stuff(name)
            if stuff is None or not stuff.is_list:
                continue
            content = cast("ListContent[StuffContent]", stuff.content)
            if not content.has_gaps:
                continue
            # The one name is given the shorter list. If it is an alias, its target keeps its gaps, and so do the aliases of the
            # name, each of which reads the list as its own declaration says: each stores a value, and stays the alias it was.
            storing_aliases = [alias for alias in self.get_aliases_for(name) if alias not in self.root]
            kept_lists.append(KeptList(name=name, stuff=stuff, is_alias=name not in self.root, storing_aliases=storing_aliases))
            for alias in storing_aliases:
                self.root[alias] = stuff
            self.root[name] = stuff.model_copy(update={"content": content.without_gaps()})
        return kept_lists

    def take_back_with_gaps(self, *, kept_lists: Iterable[KeptList]) -> None:
        """Put back the lists `hand_over_without_gaps` took out, except under a name that the pipe wrote anew.

        The memory may be another object than the one they were taken from, as the one a pipe run elsewhere came back with.
        """
        for kept_list in kept_lists:
            held_stuff = self.root.get(kept_list.name)
            if held_stuff is None or held_stuff.stuff_code != kept_list.stuff.stuff_code:
                # Written, made absent or linked again meanwhile, and its aliases with it.
                continue
            if kept_list.is_alias and kept_list.name in self.aliases:
                del self.root[kept_list.name]
            else:
                self.root[kept_list.name] = kept_list.stuff
            still_aliases = self.get_aliases_for(kept_list.name)
            self._clear_values_stored_by(aliases=[alias for alias in kept_list.storing_aliases if alias in still_aliases])

    def set_alias(self, alias: str, *, target: str) -> None:
        """Add an alias pointing to a target name."""
        if alias == target:
            msg = f"Cannot create alias '{alias}' pointing to itself"
            raise WorkingMemoryConsistencyError(msg)
        if target not in self.root or target in self.aliases:
            msg = f"Cannot create alias to non-existent target '{target}'"
            raise WorkingMemoryConsistencyError(msg)
        self.remove_stuff(name=alias)
        self.aliases[alias] = target

    def add_alias(self, alias: str, *, target: str) -> None:
        """Add an alias pointing to a target name, or link an alias again, to the same target or another.

        Raises:
            WorkingMemoryConsistencyError: The name holds a value of its own, which the alias would hide.
        """
        if alias in self.root and alias not in self.aliases:
            msg = f"Cannot add alias '{alias}' as it already exists"
            raise WorkingMemoryConsistencyError(msg)
        self.set_alias(alias=alias, target=target)

    def remove_alias(self, alias: str) -> None:
        """Remove an alias if it exists."""
        if alias in self.aliases:
            del self.aliases[alias]
            self.remove_stuff(name=alias)

    def remove_alias_to_main_stuff(self) -> None:
        """Remove the alias pointing to the main stuff if it exists."""
        self.remove_alias(alias=MAIN_STUFF_NAME)

    def _clear_values_stored_by(self, *, aliases: list[str]) -> None:
        """Have each of these aliases read its target again rather than the value it stores, if it stores one."""
        for alias in aliases:
            self.root.pop(alias, None)

    def get_aliases_for(self, target: str) -> list[str]:
        """Get all aliases pointing to a target name."""
        return [alias for alias, t in self.aliases.items() if t == target]

    def list_keys(self) -> list[str]:
        return list(self.root.keys()) + [alias for alias in self.aliases if alias not in self.root]

    ################################################################################################
    # ContextProviderAbstract
    ################################################################################################

    @override
    def generate_context(self) -> dict[str, Any]:
        artefact_dict: StuffArtefactDict = {}
        for name, stuff in self.root.items():
            artefact_dict[name] = stuff.make_artefact()
        for alias, target in self.aliases.items():
            # An alias outlives its target's resolution as an absence (`record_resolved_absence`), and then names nothing.
            if alias not in self.root and target in artefact_dict:
                artefact_dict[alias] = artefact_dict[target]
        return artefact_dict

    @override
    def is_variable_present(self, *, name: str) -> bool:
        # Read as `get_optional_stuff` reads: an alias whose target was later resolved absent outlives it and holds nothing.
        return self.get_optional_stuff(name=name) is not None

    @override
    def get_typed_object_or_attribute(self, name: str, *, wanted_type: type[Any] | None = None, accept_list: bool = False) -> Any:
        """Retrieve a typed object or nested attribute from working memory.

        This method is primarily used to:

        - Find specific content types that require special handling when passed to LLMs,
          such as Images and Documents. These types need to be formatted differently
          in LLM prompts compared to plain text content.
        - Find the list of items to iterate over in a PipeBatch operation.

        Supports dot-notation for accessing nested attributes (e.g., "stuff_name.attribute.sub_attr").
        When the base stuff contains ListContent, extracts the specified attribute from each item.

        Args:
            name: The name of the stuff, optionally followed by dot-separated attribute path
                  (e.g., "my_stuff" or "my_stuff.nested_attr.deeper_attr")
            wanted_type: Optional type to validate the retrieved content against. If provided
                         and the content doesn't match, raises WorkingMemoryTypeError.
                         Commonly used with ImageContent, DocumentContent, etc.
            accept_list: If True, allows retrieval from ListContent stuffs. If False and the
                         content is ListContent, raises WorkingMemoryTypeError

        Returns:
            The retrieved content or attribute value. For ListContent with dot-notation,
            returns a flattened list of attribute values from each item.

        Raises:
            WorkingMemoryStuffNotFoundError: If the base stuff name doesn't exist
            WorkingMemoryStuffAttributeNotFoundError: If the attribute path is invalid
            WorkingMemoryTypeError: If type validation fails or ListContent is encountered
                                    when accept_list is False
        """
        # TODO: Refactor this method. In the python paradigm, we should not have those ".", but arrays with field names.
        if "." in name:
            # The path is walked with `attrgetter`, which follows any name: refuse the private ones.
            if private_segment := find_private_path_segment(path=name):
                raise WorkingMemoryStuffAttributeNotFoundError(
                    variable_name=name,
                    message=f"Attribute path '{name}' reads '{private_segment}', which starts with an underscore: a path reads public fields only",
                ).with_error_code(CoreCode.METHOD_TEMPLATE_PRIVATE_NAME)
            parts = name.split(".", 1)  # Split only at the first dot
            base_name = parts[0]
            attr_path_str = parts[1]  # Keep the rest as a dot-separated string

            base_stuff = self.get_stuff(base_name)
            if isinstance(base_stuff.content, ListContent):
                if not accept_list:
                    raise WorkingMemoryTypeError(
                        variable_name=name,
                        message=f"Content of '{base_name}' is ListContent, but accept_list is False",
                    )
                the_items: list[Any] = []
                list_content: ListContent[Any] = base_stuff.content  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType]
                # A path that goes on past a list leaves its gaps out, which have no such attribute.
                for item in list_content.values:
                    item_content = attrgetter(attr_path_str)(item)
                    # check type
                    if isinstance(item_content, list):
                        for item_content_item in item_content:  # pyright: ignore[reportUnknownVariableType]
                            if item_content_item is None:
                                continue
                            if wanted_type and not isinstance(item_content_item, wanted_type):
                                raise WorkingMemoryTypeError(
                                    variable_name=name,
                                    message=(
                                        f"Item of '{base_name}' is of type '{type(item_content_item).__name__}', "  # pyright: ignore[reportUnknownArgumentType]
                                        f"it should be '{wanted_type.__name__}'"
                                    ),
                                )
                            the_items.append(item_content_item)
                    else:
                        if item_content is None:
                            continue
                        if wanted_type and not isinstance(item_content, wanted_type):
                            raise WorkingMemoryTypeError(
                                variable_name=name,
                                message=(
                                    f"Item of item_content from '{base_name} [item] {attr_path_str}' is of type '{type(item_content).__name__}', "
                                    f"it should be '{wanted_type.__name__}'"
                                ),
                            )
                        the_items.append(item_content)
                return the_items
            try:
                stuff_content = attrgetter(attr_path_str)(base_stuff.content)
            except AttributeError as exc:
                raise WorkingMemoryStuffAttributeNotFoundError(
                    variable_name=name,
                    message=f"Stuff attribute not found in attribute path '{name}': {exc}",
                ) from exc

            # Sometimes, some stuff content are Optional, therefore can be None. So Do not impose a wanted type
            if stuff_content is not None and wanted_type is not None and not isinstance(stuff_content, wanted_type):
                raise WorkingMemoryTypeError(
                    variable_name=name,
                    message=f"Content at '{name}' is of type '{type(stuff_content).__name__}', it should be '{wanted_type.__name__}'",
                )

            return stuff_content

        top_level_content = self.get_stuff(name).content
        if isinstance(top_level_content, ListContent):
            top_level_content = cast("ListContent[Any]", top_level_content)
            if wanted_type is ListContent:
                return top_level_content.items
            else:
                if not accept_list:
                    raise WorkingMemoryTypeError(
                        variable_name=name,
                        message=f"Content of '{name}' is ListContent, but accept_list is False",
                    )
                top_level_content_items = self._get_typed_items_from_list_content(list_content=top_level_content, wanted_type=wanted_type)
                if top_level_content_items is None and wanted_type is not None:
                    raise WorkingMemoryTypeError(
                        variable_name=name,
                        message=f"Content of '{name}' is ListContent, but some of its items are not of type '{wanted_type.__name__}'",
                    )
                if top_level_content_items is not None and len(top_level_content_items) == 0:
                    raise WorkingMemoryTypeError(
                        variable_name=name,
                        message=f"Content of '{name}' is ListContent, but it is empty",
                    ).with_error_code(CoreCode.INPUT_INVALID)
                return top_level_content_items

        if wanted_type is not None and not isinstance(top_level_content, wanted_type):
            raise WorkingMemoryTypeError(
                variable_name=name,
                message=f"Content of '{name}' is of type '{type(top_level_content).__name__}', it should be '{wanted_type.__name__}'",
            )

        return top_level_content

    def _get_typed_items_from_list_content(self, list_content: ListContent[Any], *, wanted_type: type[Any] | None) -> list[Any] | None:
        """Extract items from ListContent with optional type validation.

        Used to collect specific content types (e.g., Images, Documents) from lists
        that require special handling when passed to LLMs.

        Flattens nested lists and filters out None values and gaps, which hold no such content. If any item
        fails type validation, returns None to indicate failure.

        Args:
            list_content: The ListContent to extract items from
            wanted_type: Optional type to validate each item against (e.g., ImageContent,
                         DocumentContent). If None, no type checking is performed

        Returns:
            A list of extracted items if all items pass type validation,
            or None if any item fails validation
        """
        the_items: list[Any] = []
        for item in list_content.values:
            item_content = item
            # check type
            if isinstance(item_content, list):
                for item_content_item in item_content:  # pyright: ignore[reportUnknownVariableType]
                    if item_content_item is None:
                        continue
                    if wanted_type and not isinstance(item_content_item, wanted_type):
                        return None
                    the_items.append(item_content_item)
            else:
                if item_content is None:
                    continue
                if wanted_type and not isinstance(item_content, wanted_type):
                    return None
                the_items.append(item_content)
        return the_items

    ################################################################################################
    # Stuff accessors
    ################################################################################################

    def get_stuff_as(self, name: str, *, content_type: type[StuffContentType]) -> StuffContentType:
        """Get stuff content as StuffContentType."""
        return self.get_stuff(name=name).content_as(content_type=content_type)

    def get_stuff_as_list(self, name: str, *, item_type: type[StuffContentType]) -> ListContent[StuffContentType]:
        """Get stuff content as ListContent with items of type StuffContentType.
        If the items are of possibly various types, use item_type=StuffContent.

        A list with a missing item is refused: `get_stuff_as_list_with_gaps` reads it.
        """
        return self.get_stuff(name=name).as_list_of_fixed_content_type(item_type=item_type)

    def get_stuff_as_list_with_gaps(self, name: str, *, item_type: type[StuffContentType]) -> ListContent[StuffContentType | GapContent]:
        """Get stuff content as a ListContent in which a `GapContent` stands in the place of each missing item.

        It is how a function reads an input declared `X?[]`: a gap is false, and its `reason` says why the item is missing.
        """
        return self.get_stuff(name=name).as_list_with_gaps(item_type=item_type)

    def get_list_stuff_first_item_as(self, name: str, *, item_type: type[StuffContentType]) -> StuffContentType:
        """Get stuff content as ListContent with items of type StuffContentType then return the first item."""
        return self.get_stuff_as_list(name=name, item_type=item_type).items[0]

    def get_stuff_as_text(self, name: str) -> TextContent:
        """Get stuff content as TextContent if applicable."""
        return self.get_stuff(name=name).as_text

    def get_stuff_as_str(self, name: str) -> str:
        """Get stuff content as string if applicable, a stored text having been loaded."""
        return self.get_stuff_as_text(name=name).require_text()

    def get_stuff_as_image(self, name: str) -> ImageContent:
        """Get stuff content as ImageContent if applicable."""
        return self.get_stuff(name=name).as_image

    def get_stuff_as_text_and_image(self, name: str) -> TextAndImagesContent:
        """Get stuff content as TextAndImageContent if applicable."""
        return self.get_stuff(name=name).as_text_and_image

    def get_stuff_as_document(self, name: str) -> DocumentContent:
        """Get stuff content as DocumentContent if applicable."""
        return self.get_stuff(name=name).as_document

    def get_stuff_as_audio(self, name: str) -> AudioContent:
        """Get stuff content as AudioContent if applicable."""
        return self.get_stuff(name=name).as_audio

    def get_stuff_as_transcript(self, name: str) -> TranscriptContent:
        """Get stuff content as TranscriptContent if applicable."""
        return self.get_stuff(name=name).as_transcript

    def get_stuff_as_number(self, name: str) -> NumberContent:
        """Get stuff content as NumberContent if applicable."""
        return self.get_stuff(name=name).as_number

    def get_stuff_as_yes_no(self, name: str) -> YesNoContent:
        """Get stuff content as YesNoContent if applicable."""
        return self.get_stuff(name=name).as_yes_no

    def get_stuff_as_choice(self, name: str) -> ChoiceContent:
        """Get stuff content as ChoiceContent if applicable."""
        return self.get_stuff(name=name).as_choice

    def get_stuff_as_rating(self, name: str) -> RatingContent:
        """Get stuff content as RatingContent if applicable."""
        return self.get_stuff(name=name).as_rating

    def get_stuff_as_date(self, name: str) -> DateContent:
        """Get stuff content as DateContent if applicable."""
        return self.get_stuff(name=name).as_date

    def get_stuff_as_html(self, name: str) -> HtmlContent:
        """Get stuff content as HtmlContent if applicable."""
        return self.get_stuff(name=name).as_html

    def get_stuff_as_mermaid(self, name: str) -> MermaidContent:
        """Get stuff content as MermaidContent if applicable."""
        return self.get_stuff(name=name).as_mermaid

    ################################################################################################
    # Main stuff accessors
    ################################################################################################

    def main_stuff_as(self, content_type: type[StuffContentType]) -> StuffContentType:
        """Get main stuff content as StuffContentType."""
        return self.get_stuff_as(name=MAIN_STUFF_NAME, content_type=content_type)

    def main_stuff_as_list(self, item_type: type[StuffContentType]) -> ListContent[StuffContentType]:
        """Get main stuff content as ListContent with items of type StuffContentType.
        If the items are of possibly various types, use item_type=StuffContent.
        """
        return self.get_stuff_as_list(name=MAIN_STUFF_NAME, item_type=item_type)

    def main_stuff_as_list_with_gaps(self, *, item_type: type[StuffContentType]) -> ListContent[StuffContentType | GapContent]:
        """Get main stuff content as a ListContent in which a `GapContent` stands in the place of each missing item."""
        return self.get_stuff_as_list_with_gaps(name=MAIN_STUFF_NAME, item_type=item_type)

    def main_list_stuff_first_item_as(self, item_type: type[StuffContentType]) -> StuffContentType:
        """Get main stuff content as first list item of type StuffContentType."""
        return self.get_list_stuff_first_item_as(name=MAIN_STUFF_NAME, item_type=item_type)

    @property
    def main_stuff_as_text(self) -> TextContent:
        """Get main stuff content as TextContent if applicable."""
        return self.get_stuff_as_text(name=MAIN_STUFF_NAME)

    @property
    def main_stuff_as_image(self) -> ImageContent:
        """Get main stuff content as ImageContent if applicable."""
        return self.get_stuff_as_image(name=MAIN_STUFF_NAME)

    @property
    def main_stuff_as_text_and_image(self) -> TextAndImagesContent:
        """Get main stuff content as TextAndImageContent if applicable."""
        return self.get_stuff_as_text_and_image(name=MAIN_STUFF_NAME)

    @property
    def main_stuff_as_number(self) -> NumberContent:
        """Get main stuff content as NumberContent if applicable."""
        return self.get_stuff_as_number(name=MAIN_STUFF_NAME)

    @property
    def main_stuff_as_yes_no(self) -> YesNoContent:
        """Get main stuff content as YesNoContent if applicable."""
        return self.get_stuff_as_yes_no(name=MAIN_STUFF_NAME)

    @property
    def main_stuff_as_choice(self) -> ChoiceContent:
        """Get main stuff content as ChoiceContent if applicable."""
        return self.get_stuff_as_choice(name=MAIN_STUFF_NAME)

    @property
    def main_stuff_as_rating(self) -> RatingContent:
        """Get main stuff content as RatingContent if applicable."""
        return self.get_stuff_as_rating(name=MAIN_STUFF_NAME)

    @property
    def main_stuff_as_date(self) -> DateContent:
        """Get main stuff content as DateContent if applicable."""
        return self.get_stuff_as_date(name=MAIN_STUFF_NAME)

    @property
    def main_stuff_as_html(self) -> HtmlContent:
        """Get main stuff content as HtmlContent if applicable."""
        return self.get_stuff_as_html(name=MAIN_STUFF_NAME)

    @property
    def main_stuff_as_markdown(self) -> MarkdownContent:
        """Get main stuff content as MarkdownContent if applicable."""
        return self.main_stuff_as(content_type=MarkdownContent)

    @property
    def main_stuff_as_mermaid(self) -> MermaidContent:
        """Get main stuff content as MermaidContent if applicable."""
        return self.get_stuff_as_mermaid(name=MAIN_STUFF_NAME)

    ################################################################################################
    # Serialization
    ################################################################################################

    def smart_dump(self) -> dict[str, Any]:
        """Serialize the working memory as a dictionary.

        Each stuff comes out in the standard's wire form, ``{"concept": "<domain>.<Code>",
        "content": …}`` beside its ``stuff_code`` and ``stuff_name``: ``StuffAbstract``
        serializes ``concept`` as the ref string, so the definition the in-memory ``Concept``
        carries never leaves the runtime. The dump is a record and is not meant to be read back:
        it writes a list as ``{"items": […]}`` with no class marker, which ``hydrate_working_memory``
        does not read as a list. ``dump_for_transport`` writes the form that function reads.
        Refused, as the transport dump is, when writing the contents out would repeat their shared
        parts past this runtime's limits (`pipelex.core.stuffs.repeated_values`).
        """
        self.ensure_contents_repeats_within_limits()
        return self.model_dump(serialize_as_any=True)

    def ensure_contents_repeats_within_limits(self) -> None:
        """Refuse a dump of the contents that would repeat their shared parts past this runtime's limits.

        Each pipe's output is held to the limits as it is produced; the contents are measured together here because two
        of them may share one part, which a dump writes once for each. A run checks its output here when it ends, before
        anything is told that it completed (`PipeRun`), and every dump checks again.

        Raises:
            RepeatedValuesOverLimitError: A dump of the contents would repeat more than the limits allow.
        """
        contents: list[StuffContent] = [stuff.content for stuff in self.root.values()]
        ensure_repeats_within_limits(value=contents, slot="the run's values")

    def dump_for_transport(self) -> dict[str, Any]:
        """Serialize for cross-process transport with explicit ListContent representation.

        Like smart_dump(), but serializes ListContent as a plain list instead of
        ``{"items": [...]}``.  This removes the ambiguity at hydration time: a
        ``list`` content value is always a ListContent, a ``dict`` is always a
        single StuffContent. Each stuff's ``concept`` is the ref string here too;
        the hydrator resolves it through the library the far side has loaded.

        Per-item type metadata for the list path is written under the
        pipelex-private keys ``__pipelex_class__`` / ``__pipelex_module__``
        rather than kajson's reserved ``__class__`` / ``__module__``.  This
        keeps kajson's universal decoder out of the loop at the Temporal
        data-converter boundary — pipelex's hydrator binds the class against
        the per-workflow ``ClassRegistry`` instead, which is the only place
        dynamic-concept classes are registered in a true 3-process topology.
        """
        self.ensure_contents_repeats_within_limits()
        raw = self.model_dump(serialize_as_any=True)
        raw_root = raw.get("root", {})
        for stuff_name, stuff in self.root.items():
            content = stuff.content
            if isinstance(content, ListContent) and stuff_name in raw_root:
                list_content = cast("ListContent[StuffContent]", content)
                serialized_items: list[dict[str, Any]] = []
                for item in list_content.items:
                    # Preserve per-item type metadata for the hydration side.
                    # These keys are deliberately in pipelex's private namespace
                    # (NOT kajson's `__class__` / `__module__`) so that kajson's
                    # universal decoder leaves the nested dict alone at the
                    # Temporal data-converter boundary — class binding is
                    # pipelex's job, not kajson's, since the dynamic class may
                    # only exist in a per-workflow ClassRegistry.
                    serialized_items.append(_encode_content_with_class_markers(item))
                raw_root[stuff_name]["content"] = serialized_items
            elif not stuff.concept.declares_a_structure_class and stuff_name in raw_root:
                # A structureless concept (`native.Anything`) names no content class, so the
                # hydrator cannot find one through the concept: a single content carries its own
                # class markers, exactly as a list item does.
                raw_root[stuff_name]["content"] = _encode_content_with_class_markers(cast("StuffContent", content))
            elif isinstance(content, CompositeContent) and stuff_name in raw_root:
                # Composite components are extra="allow" fields: a plain model_dump loses
                # their classes, so stamp each component with the same pipelex-private
                # markers as list items. The nesting convention mirrors the top level:
                # a list value is a ListContent, a dict value is a single StuffContent.
                raw_root[stuff_name]["content"] = _encode_composite_for_transport(content)
        return raw


def _encode_content_with_class_markers(content: StuffContent) -> dict[str, Any]:
    """Serialize one StuffContent with pipelex-private class markers for hydration, a list's gap as its absence document alone,
    which says what it is.
    """
    if isinstance(content, GapContent):
        return content.model_dump()
    if _is_of_the_generic_list_class(content=content):
        # A list held in a list: it says nothing of its items' class, so each carries its own markers, and it is marked by
        # the class it is rebuilt as, never by one parametrized with its items', which no registry holds. A structure class
        # that is itself a list is written as any other class: it says what its items are, and may have fields of its own.
        nested_list = cast("ListContent[StuffContent]", content)
        return {
            "items": [_encode_content_with_class_markers(item) for item in nested_list.items],
            "__pipelex_class__": ListContent.__name__,
            "__pipelex_module__": ListContent.__module__,
        }
    if isinstance(content, CompositeContent):
        content_dict = _encode_composite_for_transport(content)
    else:
        content_dict = content.model_dump(serialize_as_any=True)
    content_dict["__pipelex_class__"] = type(content).__name__
    content_dict["__pipelex_module__"] = type(content).__module__
    return content_dict


def _is_of_the_generic_list_class(*, content: StuffContent) -> bool:
    """Whether a content is a `ListContent`, parametrized or not, rather than an instance of a class made from it."""
    content_class = type(content)
    return (content_class.__pydantic_generic_metadata__["origin"] or content_class) is ListContent


def _encode_composite_for_transport(composite: CompositeContent) -> dict[str, Any]:
    """Serialize a CompositeContent's components, each carrying its class markers.

    A ListContent component is encoded as a plain list of marker-stamped item dicts
    (same shape rule as the top-level transport format: list ⇒ ListContent, dict ⇒
    single StuffContent), so the hydration side rebuilds typed contents without
    heuristics.
    """
    encoded: dict[str, Any] = {}
    for component_name, component_value in composite.components.items():
        if isinstance(component_value, ListContent):
            list_component = cast("ListContent[StuffContent]", component_value)
            encoded[component_name] = [_encode_content_with_class_markers(item) for item in list_component.items]
        elif isinstance(component_value, StuffContent):
            encoded[component_name] = _encode_content_with_class_markers(component_value)
        else:
            encoded[component_name] = component_value
    return encoded
