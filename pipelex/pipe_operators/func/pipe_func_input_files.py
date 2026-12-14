"""The files of a `PipeFunc` step's declared inputs, written on disk for its function to open.

A document, an image or an audio reaches a function as a reference, and the function opens the file itself through
`working_memory.file_path(document)`, which gives the path of a local copy. This module makes those copies. It finds every
file the step's declared inputs hold, nested ones included, and no other file of the run; it checks each URL against the
run's read scope before anything is read; and it reads the files one at a time, under a limit for one file and another for
the files of one call together, writing each to disk before it reads the next, so a process serving many calls never holds
more than one file of a call in memory.

The copies serve two arms of one seam:

- **The function runs in this process** (`memory_with_input_files`): the copies sit in a temporary directory that lives as
  long as the call.
- **The function runs in a sandbox**, which reaches no storage: the host writes the copies and a manifest into a directory
  (`write_input_files_for_sandbox` in `pipe_func_execution_transport`), its sandbox client carries that directory over, and
  the process that runs the call there reads the manifest (`read_input_file_paths`).

**The layout of the directory.** Each file sits in a numbered directory of its own, `1/report.xlsx`, `2/report.xlsx`, so a
file keeps its own name and two files of one name never meet. Beside them, `manifest.json` maps each file to its URL, named
by its SHA-256 so that the manifest never carries a data URL whole or a signed link.

**The name of a copy.** It is the name the file is known by, cleaned as the name of a produced file is: no directory, no
character a file system refuses, a bounded length. Its extension is kept, since a reader such as `openpyxl` refuses a path
whose extension it does not know, and comes from the file's type when the name has none.
"""

import re
import shutil
import tempfile
from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path, PurePosixPath
from typing import Final, NamedTuple
from urllib.parse import unquote, urlsplit

from mthds.protocol.problem.registry import CoreCode
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from pipelex import log
from pipelex.config import fetch_max_bytes
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.file_content import FileContent, file_name_of, format_file_value_path, iter_every_file_content
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.pipe_operators.func.exceptions import PipeFuncExecutionError, PipeFuncInputFileError
from pipelex.system.entry_file_reads import entry_file_url_digest
from pipelex.tools.misc.async_utils import WorkerThreads
from pipelex.tools.misc.bounded_body_decoder import raw_bound_of
from pipelex.tools.misc.exceptions import RemoteFileFetchError, RemoteFileSizeBound, RemoteFileTooLargeError
from pipelex.tools.misc.filetype_utils import (
    FILE_HEAD_NB_BYTES,
    UNKNOWN_FILE_TYPE,
    ZIP_MIME_TYPE,
    guess_file_type_from_bytes,
    identify_audio_mime_type,
    identify_mime_type,
    is_known_file_extension,
    is_unknown_media_type,
    mime_type_to_extension,
)
from pipelex.tools.misc.produced_file_name import build_produced_file_name, clean_rendered_name
from pipelex.tools.network.exceptions import SsrfBlockedError
from pipelex.tools.storage.exceptions import StorageFileNotFoundError
from pipelex.tools.storage.storage_provider_abstract import StorageProviderAbstract
from pipelex.tools.uri.data_url_exceptions import DataUrlError
from pipelex.tools.uri.exceptions import UriContentTooLargeError
from pipelex.tools.uri.resolved_uri import ResolvedHttpUrl
from pipelex.tools.uri.uri_bytes import UriBytes, load_bytes_and_mime_type_from_any_uri
from pipelex.tools.uri.uri_read_scope import authorize_uri_read
from pipelex.tools.uri.uri_resolver import resolve_uri

INPUT_FILES_MANIFEST_NAME: Final[str] = "manifest.json"
"""The manifest's name in a directory of input files, which no file can take: each sits in a numbered directory."""

# What a name ends with when it carries an extension: a dot and a few letters or digits, one of them a letter, so that the
# `.2` of `budget v1.2` and the `. Smith` of `Mr. Smith` are parts of a name and not extensions.
_EXTENSION: Final[re.Pattern[str]] = re.compile(r"\.(?=[0-9]*[A-Za-z])[A-Za-z0-9]{1,16}\Z")
# The types of a file that only contains others. A name whose suffix this package does not know keeps it when its bytes
# say no more than that, since many formats are such an archive under an extension of their own.
_ARCHIVE_MIME_TYPES: Final[frozenset[str]] = frozenset({ZIP_MIME_TYPE, "application/x-tar"})
_PATH_SEPARATORS: Final[re.Pattern[str]] = re.compile(r"[/\\]")

# The writes and the deletions of input files, off the event loop. A cancelled call waits for a write under way before its
# directory is deleted, so no file appears in it afterwards.
INPUT_FILE_THREADS: Final[WorkerThreads] = WorkerThreads(name="pipe-func-input-files", max_workers=4)


class PipeFuncInputFile(BaseModel):
    """One file handed to a `PipeFunc`'s function, as the manifest of its directory lists it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    url_digest: str = Field(description="The SHA-256 of the file's URL as the working memory carries it, in lowercase hexadecimal.")
    path: str = Field(description="The file's path in the directory of input files, with forward slashes, such as `1/report.xlsx`.")
    size: int = Field(ge=0, description="The file's size in bytes.")


class PipeFuncInputFilesManifest(BaseModel):
    """The manifest of a directory of input files: every file of the step's declared inputs, each distinct URL once."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    files: list[PipeFuncInputFile]

    @property
    def total_bytes(self) -> int:
        """What the files hold together, in bytes."""
        return sum(input_file.size for input_file in self.files)


class InputFileToRead(NamedTuple):
    """A file a declared input holds: its content, the step's input, and the path down to the file, the input included."""

    content: FileContent
    input_name: str
    field: str


def find_input_files(*, working_memory: WorkingMemory, input_names: Sequence[str]) -> list[InputFileToRead]:
    """Every file the named inputs hold, at any depth, each distinct URL once, under the first path that names it.

    An input the memory does not hold, such as an absent optional one, holds no file.
    """
    files_by_url: dict[str, InputFileToRead] = {}
    for input_name in input_names:
        stuff = working_memory.get_optional_stuff(input_name)
        if stuff is None:
            continue
        for path, content in iter_every_file_content(value=stuff.content, path=(input_name,)):
            if content.url not in files_by_url:
                files_by_url[content.url] = InputFileToRead(content=content, input_name=input_name, field=format_file_value_path(path))
    return list(files_by_url.values())


async def write_input_files(
    *,
    files_to_read: Sequence[InputFileToRead],
    directory: Path,
    read_scope: str | None,
    storage_provider: StorageProviderAbstract,
    max_file_bytes: int,
    max_total_bytes: int | None,
) -> PipeFuncInputFilesManifest:
    """Read each file under the run's read scope and write it into `directory`, one file at a time.

    Every URL is checked before anything is read, so a file the run may not read refuses the call before any IO. When a
    file cannot be read or passes a limit, the files already written are deleted.

    Args:
        files_to_read: The files, as `find_input_files` lists them.
        directory: An existing, empty directory, which the caller deletes once the call is over.
        read_scope: The run's read scope, `None` for an unscoped run, which reads everything.
        storage_provider: The provider that reads the run's stored files.
        max_file_bytes: The most bytes one file may hold. A file at an http(s) URL is held to
            `[runtime.network] max_fetch_bytes` as well.
        max_total_bytes: The most bytes the files may hold together, `None` for no limit.

    Returns:
        The manifest of the files written, in the order given. Nothing writes it to disk here.

    Raises:
        UriReadRefusedError: A URL is a storage key outside the run's read scope, or a local path, on a scoped run.
        SsrfBlockedError: An http(s) URL, or one of its redirects, leads to a private address.
        PipeFuncInputFileError: A file does not exist, cannot be read, or passes a limit.
    """
    for file_to_read in files_to_read:
        authorize_uri_read(
            uri=file_to_read.content.url,
            read_scope=read_scope,
            position=f"the file '{file_to_read.field}'",
            input_name=file_to_read.input_name,
            field=file_to_read.field,
        )
    written_files: list[PipeFuncInputFile] = []
    total_bytes = 0
    is_complete = False
    try:
        for file_number, file_to_read in enumerate(files_to_read, start=1):
            # The file's bytes live in that call alone, so they are freed before the next file is read.
            written_file = await _read_and_write_file(
                file_to_read=file_to_read,
                directory=directory,
                file_number=file_number,
                storage_provider=storage_provider,
                max_file_bytes=max_file_bytes,
                max_total_bytes=max_total_bytes,
                total_bytes_before=total_bytes,
            )
            written_files.append(written_file)
            total_bytes += written_file.size
        is_complete = True
    finally:
        if not is_complete:
            await _delete_directories(directories=[directory / str(file_number) for file_number in range(1, len(files_to_read) + 1)])
    return PipeFuncInputFilesManifest(files=written_files)


async def write_input_files_manifest(*, manifest: PipeFuncInputFilesManifest, directory: Path) -> None:
    """Write the manifest beside the files it lists, for the process that runs the call to read (`read_input_file_paths`)."""
    await INPUT_FILE_THREADS.run((directory / INPUT_FILES_MANIFEST_NAME).write_text, manifest.model_dump_json(), encoding="utf-8")


def read_input_file_paths(*, directory: Path) -> dict[str, Path]:
    """The files a host handed to this call, by the digest of their URL, read from the manifest of their directory.

    The manifest is data that crossed a process boundary, so each entry is checked: a path that is absolute, climbs out
    of the directory or leaves it through a link, or that names no file, refuses the call.

    Raises:
        PipeFuncExecutionError: The directory holds no manifest that reads as one, or an entry names no file inside it.
    """
    try:
        manifest = PipeFuncInputFilesManifest.model_validate_json((directory / INPUT_FILES_MANIFEST_NAME).read_bytes())
    except (OSError, ValidationError) as exc:
        msg = f"The directory of input files handed to the PipeFunc call holds no readable '{INPUT_FILES_MANIFEST_NAME}'"
        raise PipeFuncExecutionError(msg) from exc
    root = directory.resolve()
    file_paths: dict[str, Path] = {}
    for file_number, input_file in enumerate(manifest.files, start=1):
        try:
            file_path = (root / input_file.path).resolve()
            is_inside = file_path.is_relative_to(root) and file_path.is_file()
        except (OSError, ValueError) as exc:
            msg = f"Entry {file_number} of the manifest of the PipeFunc call's input files is not a path"
            raise PipeFuncExecutionError(msg) from exc
        if not is_inside:
            msg = f"Entry {file_number} of the manifest of the PipeFunc call's input files names no file of its directory"
            raise PipeFuncExecutionError(msg)
        file_paths[input_file.url_digest] = file_path
    return file_paths


@asynccontextmanager
async def memory_with_input_files(
    *,
    working_memory: WorkingMemory,
    input_names: Sequence[str],
    read_scope: str | None,
    storage_provider: StorageProviderAbstract,
) -> AsyncGenerator[WorkingMemory]:
    """The memory a function running in this process receives, with a local copy of each file of its declared inputs.

    The copies sit in a temporary directory of the call's own, deleted on every path when the scope ends, and their
    paths on the call's own view of the memory (`WorkingMemory.with_file_paths`), so two calls running at once on one
    document each have their copy. One file is held to `[runtime.network] max_fetch_bytes`, the most bytes any read of a
    URL takes in this process, and the files of the call to no limit together.

    Raises:
        UriReadRefusedError: A URL is a storage key outside the run's read scope, or a local path, on a scoped run.
        SsrfBlockedError: An http(s) URL, or one of its redirects, leads to a private address.
        PipeFuncInputFileError: A file does not exist, cannot be read, or is past the limit.
    """
    files_to_read = find_input_files(working_memory=working_memory, input_names=input_names)
    if not files_to_read:
        yield working_memory.with_file_paths(file_paths={})
        return
    directory = Path(tempfile.mkdtemp(prefix="pipelex_pipe_func_files_"))
    try:
        manifest = await write_input_files(
            files_to_read=files_to_read,
            directory=directory,
            read_scope=read_scope,
            storage_provider=storage_provider,
            max_file_bytes=fetch_max_bytes(),
            max_total_bytes=None,
        )
        yield working_memory.with_file_paths(
            file_paths={input_file.url_digest: directory / input_file.path for input_file in manifest.files},
        )
    finally:
        await _delete_directories(directories=[directory])


async def _delete_directories(*, directories: Sequence[Path]) -> None:
    """Delete these directories and the files in them, off the event loop, whatever happens to the call meanwhile.

    A cancellation withdraws a deletion no thread has taken yet, and the files are a caller's, so they are then deleted
    here, on the event loop, before the cancellation goes through.
    """
    try:
        await INPUT_FILE_THREADS.run(_remove_directories, directories=directories)
    finally:
        _remove_directories(directories=directories)
        if any(directory.exists() for directory in directories):
            log.warning("Local copies of a PipeFunc call's input files could not be deleted")


def _remove_directories(*, directories: Sequence[Path]) -> None:
    for directory in directories:
        if directory.exists():
            shutil.rmtree(directory, ignore_errors=True)


async def _read_and_write_file(
    *,
    file_to_read: InputFileToRead,
    directory: Path,
    file_number: int,
    storage_provider: StorageProviderAbstract,
    max_file_bytes: int,
    max_total_bytes: int | None,
    total_bytes_before: int,
) -> PipeFuncInputFile:
    """Read one file, within its own limit and what the call has left, and write it into its numbered directory.

    Raises:
        SsrfBlockedError: The http(s) URL, or one of its redirects, leads to a private address.
        PipeFuncInputFileError: The file does not exist, cannot be read, or passes a limit.
        PipeFuncExecutionError: This host cannot write the file.
    """
    loaded = await _load_input_file(
        file_to_read=file_to_read,
        storage_provider=storage_provider,
        max_file_bytes=max_file_bytes,
        max_total_bytes=max_total_bytes,
        total_bytes_before=total_bytes_before,
    )
    file_name = local_file_name(content=file_to_read.content, head=loaded.data[:FILE_HEAD_NB_BYTES], read_mime_type=loaded.mime_type)
    try:
        return await INPUT_FILE_THREADS.run(
            _write_file, data=loaded.data, url=file_to_read.content.url, directory=directory, file_number=file_number, file_name=file_name
        )
    except OSError as exc:
        # This host's disk, not the caller's file: the system's own text names a path on the host, so the message does not.
        msg = f"The file '{file_to_read.field}' could not be written on the host for the PipeFunc to open: {type(exc).__name__}"
        raise PipeFuncExecutionError(msg) from exc


def _write_file(*, data: bytes, url: str, directory: Path, file_number: int, file_name: str) -> PipeFuncInputFile:
    file_directory = directory / str(file_number)
    file_directory.mkdir()
    (file_directory / file_name).write_bytes(data)
    # The digest is taken here, off the event loop, since a data URL is as long as its file.
    return PipeFuncInputFile(url_digest=entry_file_url_digest(url=url), path=f"{file_number}/{file_name}", size=len(data))


async def _load_input_file(
    *,
    file_to_read: InputFileToRead,
    storage_provider: StorageProviderAbstract,
    max_file_bytes: int,
    max_total_bytes: int | None,
    total_bytes_before: int,
) -> UriBytes:
    """The bytes of one file, each way of failing to read it turned into the refusal naming the step's input.

    Raises:
        SsrfBlockedError: The http(s) URL, or one of its redirects, leads to a private address.
        PipeFuncInputFileError: The file does not exist, cannot be read, or passes a limit.
    """
    content = file_to_read.content
    described_file = f"The file '{file_to_read.field}' of the inputs the PipeFunc declares"
    remaining_bytes = max_total_bytes - total_bytes_before if max_total_bytes is not None else None
    read_cap = max_file_bytes if remaining_bytes is None else min(max_file_bytes, remaining_bytes)
    try:
        return await load_bytes_and_mime_type_from_any_uri(
            content.url, storage_provider=storage_provider, max_bytes=read_cap, input_name=file_to_read.input_name
        )
    except (UriContentTooLargeError, RemoteFileTooLargeError) as exc:
        # The size is the file's own, and the limit what it would have to fit in, so that the caller knows what would pass.
        # Both are compressed bytes when it is the compressed body of a fetch that passed its bound, which is wider than
        # the limit it comes from (`raw_bound_of`).
        is_compressed = isinstance(exc, RemoteFileTooLargeError) and exc.bound == RemoteFileSizeBound.COMPRESSED
        read_bound = raw_bound_of(limit=read_cap) if is_compressed else read_cap
        file_bound = raw_bound_of(limit=max_file_bytes) if is_compressed else max_file_bytes
        limit = exc.limit
        if max_total_bytes is not None and read_cap < max_file_bytes and exc.limit == read_bound and exc.size <= file_bound:
            # The file is within its own limit: it is the files of the call, with this one, that pass theirs. The limit
            # given is what the files before it leave of the call's, and the message holds the figures of the call.
            if is_compressed:
                msg = (
                    f"{described_file} has a compressed body of at least {exc.size:,} bytes, past the {limit:,} compressed bytes accepted "
                    f"for what the files before it leave of the limit of {max_total_bytes:,} bytes for all the files of the call"
                )
            else:
                msg = (
                    f"{described_file} takes the files of the call to at least {total_bytes_before + exc.size:,} bytes, "
                    f"past the limit of {max_total_bytes:,} bytes for all of them"
                )
        else:
            if exc.limit == read_bound:
                limit = file_bound
            if is_compressed:
                msg = (
                    f"{described_file} has a compressed body of at least {exc.size:,} bytes, "
                    f"past the limit of {limit:,} compressed bytes for one file"
                )
            else:
                msg = f"{described_file} is at least {exc.size:,} bytes, past the limit of {limit:,} bytes for one file"
        raise _input_file_error(msg=msg, file_to_read=file_to_read, limit=limit, size=exc.size).with_error_code(CoreCode.INPUT_TOO_LARGE) from exc
    except RemoteFileFetchError as exc:
        msg = f"{described_file} could not be fetched. {exc.message}"
        raise _input_file_error(msg=msg, file_to_read=file_to_read, reason=exc.reason, host=exc.host).with_error_code(
            exc.resolve_error_code()
        ) from exc
    except SsrfBlockedError as exc:
        # A security refusal, left as it is, which names the input its URL comes from.
        exc.with_params(input=file_to_read.input_name)
        raise
    except (StorageFileNotFoundError, FileNotFoundError) as exc:
        msg = f"{described_file} does not exist"
        raise _input_file_error(msg=msg, file_to_read=file_to_read).with_error_code(CoreCode.INPUT_REFERENCE_NOT_FOUND) from exc
    except DataUrlError as exc:
        reason = "it is not a base64 data URL"
        msg = f"{described_file} cannot be read: {reason}"
        raise _input_file_error(msg=msg, file_to_read=file_to_read, reason=reason) from exc
    except (OSError, ValueError) as exc:
        # A local file the system refuses to open, or a data URL whose base64 does not decode (`binascii.Error` is a
        # `ValueError`): the exception's own text can quote a path of the host, so it is named by its class alone.
        reason = f"reading it failed ({type(exc).__name__})"
        msg = f"{described_file} cannot be read: {reason}"
        raise _input_file_error(msg=msg, file_to_read=file_to_read, reason=reason) from exc


def _input_file_error(
    *,
    msg: str,
    file_to_read: InputFileToRead,
    reason: str | None = None,
    host: str | None = None,
    limit: int | None = None,
    size: int | None = None,
) -> PipeFuncInputFileError:
    return PipeFuncInputFileError(
        msg,
        input_name=file_to_read.input_name,
        field=file_to_read.field,
        file_type=_kind_of(content=file_to_read.content),
        reason=reason,
        host=host,
        limit=limit,
        size=size,
    )


def _kind_of(*, content: FileContent) -> str:
    """What the content says its file is, which names the copy of a file that has no name of its own."""
    match content:
        case ImageContent():
            return "image"
        case DocumentContent():
            return "document"
        case AudioContent():
            return "audio"


def local_file_name(*, content: FileContent, head: bytes, read_mime_type: str | None) -> str:
    """The name of a file's local copy: the file's own name, made safe, with an extension that says what it holds.

    The name is a caller's text, so it contributes its last segment alone, whichever system's separator it uses, cleaned
    and cut to what a file system accepts (`pipelex.tools.misc.produced_file_name`). An extension it carries is kept, and
    otherwise comes from the type the file's first bytes identify, then the type its source or its value declares. A
    suffix that names no known format, such as the `.v2` of `budget.v2`, is kept as part of the name, and followed by the
    extension the first bytes give when they identify a document, an image or another such file, never when they
    identify nothing, as a text's do, or only some archive. A file with no usable name is named after what it is, such
    as `document.xlsx`.

    Args:
        content: The content holding the file's URL.
        head: The file's first bytes.
        read_mime_type: The type the file's source gave when it was read, if any.

    Returns:
        The name, never empty and never longer than 255 bytes in UTF-8.
    """
    # A lone surrogate, which a JSON string can carry, has no UTF-8 form and so cannot be part of a file's name.
    given_name = (_given_name(content=content) or "").encode("utf-8", errors="replace").decode("utf-8")
    name = clean_rendered_name(rendered=_PATH_SEPARATORS.split(given_name)[-1])
    mime_type = _identified_mime_type(content=content, head=head, read_mime_type=read_mime_type, name=name)
    extension = _extension_of_type(mime_type=mime_type)
    if suffix_match := _EXTENSION.search(name):
        suffix = suffix_match.group()
        is_format_in_bytes = guess_file_type_from_bytes(raw_bytes=head) is not None and mime_type not in _ARCHIVE_MIME_TYPES
        if is_known_file_extension(extension=suffix) or not is_format_in_bytes or not extension:
            extension = suffix
    return build_produced_file_name(rendered=name, default_name=f"{_kind_of(content=content)}{extension}")


def _given_name(*, content: FileContent) -> str | None:
    """The name the file is known by, an http(s) address lending its last segment when that says what the file is."""
    name = file_name_of(content=content)
    if name:
        return name
    try:
        resolved_uri = resolve_uri(content.url)
    except DataUrlError:
        return None
    if not isinstance(resolved_uri, ResolvedHttpUrl):
        return None
    last_segment = unquote(PurePosixPath(urlsplit(resolved_uri.url).path).name)
    # An address such as `/download` or `/report.php` says nothing of the file it serves.
    return last_segment if is_known_file_extension(extension=PurePosixPath(last_segment).suffix) else None


def _identified_mime_type(*, content: FileContent, head: bytes, read_mime_type: str | None, name: str) -> str | None:
    """The type of the file, from its first bytes, then the type its source gave, then the one its value declares, or None.

    A source that serves a file as a zip says only what contains it, so the value's own type is read first then: an Office
    file is a zip, whose first bytes do not always say more, and the value declaring a workbook tells which one it is.
    """
    declared_mime_types = [read_mime_type, content.mime_type]
    if read_mime_type == ZIP_MIME_TYPE:
        declared_mime_types.reverse()
    for declared_mime_type in declared_mime_types:
        if is_unknown_media_type(media_type=declared_mime_type):
            continue
        mime_type = _mime_type_of_file(content=content, head=head, declared_mime_type=declared_mime_type, name=name)
        if not is_unknown_media_type(media_type=mime_type):
            return mime_type
    return _mime_type_of_file(content=content, head=head, declared_mime_type=None, name=name)


def _mime_type_of_file(*, content: FileContent, head: bytes, declared_mime_type: str | None, name: str) -> str | None:
    if isinstance(content, AudioContent):
        return identify_audio_mime_type(head=head, declared_mime_type=declared_mime_type, file_name=name or None)
    return identify_mime_type(head=head, declared_mime_type=declared_mime_type, file_name=name or None)


def _extension_of_type(*, mime_type: str | None) -> str:
    """The extension of a type, with its dot, or the empty string when the type is unknown."""
    if mime_type is None or is_unknown_media_type(media_type=mime_type):
        return ""
    extension = mime_type_to_extension(mime_type)
    return "" if extension == UNKNOWN_FILE_TYPE else f".{extension}"
