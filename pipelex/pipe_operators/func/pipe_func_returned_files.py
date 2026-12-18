"""The files a `PipeFunc`'s function returns: those it wrote, checked and stored under the run's own scope, and those it points at.

A function returns a file by writing it where its working memory says (`WorkingMemory.new_file_path`) and returning a
document or an image whose `url` is that path. The function is the method author's code, so every address in what it
returns is untrusted, and the code that runs the call holds each file content of the output to one of three kinds:

- **the unchanged address of a file the step received**, in one of the inputs it declares, at any depth, with the public
  address it came with or none;
- **a file the function wrote** in the call's directory of returned files, which is checked and then stored;
- **a web address**, `http` or `https`, which the function chose or built. It is kept as a reference and never fetched here,
  as a web address given as a run's input is: a later fetch by this runtime goes through the guard on outbound fetches,
  which refuses a private destination. It is its own public address.

Any other address, such as a storage key, a local path or a data URL, fails the step as `pipe.output_invalid`, naming the
field of the output that holds it, so a function can never hand on a file of the run, of the host or of another tenant that
it was not given, nor bytes that skipped the checks of a returned file.

A file the function wrote is checked before anything reads it: its size against a limit for one file and another for
all the files of the call, its type against the platform's list read from its bytes, the absence of macros, and its
name, which may not hold a path and whose extension must agree with its bytes
(`pipelex.pipe_operators.func.pipe_func_returned_file_types`). It is then stored under
`{storage_scope}/generated/{hash}/{name}`, as the other files a run produces are, so deleting the run deletes it, and the
content returned carries the stored address, its public address, the type the bytes gave and the stored name, whatever the
function wrote in them.

**Two processes, one check.** The function may run in this process or in a sandbox that reaches no storage. Where it runs,
the paths of the files it wrote are turned into references relative to the call's directory (`mark_returned_files`),
which mean the same wherever that directory is brought. Whoever reaches the run's storage then checks and stores them
(`store_returned_files`): this process for a local run, the host of a sandbox once its client brought the directory back
(`store_large_values_of_sandbox_response` in `pipe_func_execution_transport`).
"""

import hashlib
import os
import shutil
import tempfile
from collections.abc import AsyncGenerator, Mapping, Sequence
from contextlib import asynccontextmanager
from pathlib import Path, PurePosixPath
from typing import Final, NamedTuple

from mthds.protocol.file_formats import FileFormat

from pipelex.config import get_config
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.file_content import FileContent, FileValuePath, format_file_value_path, iter_every_file_content
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.pipe_operators.func.exceptions import PipeFuncExecutionError, PipeFuncReturnedFileError, PipeFuncTransportError, ReturnedFileTypeError
from pipelex.pipe_operators.func.pipe_func_returned_file_types import (
    RETURNABLE_IMAGE_FORMATS,
    describe_file_format,
    describe_returnable_formats,
    extensions_of_format,
    format_of_extension,
    judge_returned_file_bytes,
)
from pipelex.system.storage_scope import GENERATED_CONTENT_LEAF, is_storage_scope_real
from pipelex.tools.misc.async_utils import WorkerThreads
from pipelex.tools.misc.filetype_utils import is_known_file_extension
from pipelex.tools.misc.http_utils import validate_http_url_syntax
from pipelex.tools.misc.produced_file_name import MAX_FILE_NAME_BYTES, clean_rendered_name
from pipelex.tools.storage.storage_file_name import path_safe_file_name
from pipelex.tools.storage.storage_provider_abstract import StorageProviderAbstract
from pipelex.tools.uri.data_url_exceptions import DataUrlError
from pipelex.tools.uri.resolved_uri import ResolvedHttpUrl, ResolvedLocalPath
from pipelex.tools.uri.uri_resolver import resolve_uri

RETURNED_FILE_URL_PREFIX: Final[str] = "pipe-func-returned-file:"
"""What the address of a file a function wrote starts with once it is relative to the call's directory of returned files.

It names the file by its path in that directory, such as `pipe-func-returned-file:k2x9/filled.xlsx`, so it means the same in
the sandbox the function ran in and on the host its client brought the directory to. It never leaves the code running the
call: the file is stored and the content carries its stored address, or the step fails.
"""

_TEXT_FORMATS: Final[frozenset[FileFormat]] = frozenset({FileFormat.CSV, FileFormat.TXT})

# The reads of returned files, off the event loop.
RETURNED_FILE_THREADS: Final[WorkerThreads] = WorkerThreads(name="pipe-func-returned-files", max_workers=4)

# A suffix that is an extension: a dot and a few letters or digits, one of them a letter (as `pipe_func_input_files` reads
# a name), so that the `.2` of `budget v1.2` is part of a name.
_EXTENSION_LENGTH_MAX: Final[int] = 16


class ReturnedFileLimits(NamedTuple):
    """The most bytes one returned file may hold, and the most all the files one call returns may hold together."""

    max_file_bytes: int
    max_total_bytes: int


def configured_returned_file_limits() -> ReturnedFileLimits:
    """The limits `[interpreter.pipe_func]` sets: `max_returned_file_bytes` and `max_returned_files_bytes`."""
    pipe_func_config = get_config().interpreter.pipe_func
    return ReturnedFileLimits(
        max_file_bytes=pipe_func_config.max_returned_file_bytes,
        max_total_bytes=pipe_func_config.max_returned_files_bytes,
    )


class ReceivedFileAddresses(NamedTuple):
    """The addresses of the files a step received in its declared inputs: each URL, with the public addresses it came with."""

    public_urls_by_url: Mapping[str, frozenset[str | None]]

    def holds(self, *, url: str, public_url: str | None) -> bool:
        """Whether a content carrying this address and public address is a received file, unchanged."""
        public_urls = self.public_urls_by_url.get(url)
        if public_urls is None:
            return False
        return public_url is None or public_url in public_urls


def received_file_addresses(*, working_memory: WorkingMemory, input_names: Sequence[str]) -> ReceivedFileAddresses:
    """The addresses of every file the named inputs hold, at any depth: the only stored files a function may return unwritten."""
    public_urls_by_url: dict[str, set[str | None]] = {}
    for input_name in input_names:
        stuff = working_memory.get_optional_stuff(input_name)
        if stuff is None:
            continue
        for _, content in iter_every_file_content(value=stuff.content, path=(input_name,), with_search_sources=True):
            public_urls_by_url.setdefault(content.url, set()).add(content.public_url)
    return ReceivedFileAddresses(public_urls_by_url={url: frozenset(public_urls) for url, public_urls in public_urls_by_url.items()})


def mark_returned_files(*, content: StuffContent, directory: Path) -> None:
    """Turn the address of each file the function wrote in `directory` into its reference relative to that directory.

    Called where the function ran, once it returned. An address naming a local path, or a `file://` one, inside the
    directory, through no link leading out of it, becomes `pipe-func-returned-file:<path in the directory>`. Every other
    address is left as it is, for `store_returned_files` to judge.
    """
    root = directory.resolve()
    for _, file_content in iter_every_file_content(value=content, path=(), with_search_sources=True):
        relative_path = _path_in_directory(url=file_content.url, root=root)
        if relative_path is not None:
            file_content.url = f"{RETURNED_FILE_URL_PREFIX}{relative_path}"


def _is_web_address(*, url: str) -> bool:
    """Whether an address is a well-formed `http` or `https` URL, judged on its syntax alone, without touching the network."""
    try:
        if not isinstance(resolve_uri(url), ResolvedHttpUrl):
            return False
        validate_http_url_syntax(url=url)
    except (DataUrlError, ValueError):
        return False
    return True


def _path_in_directory(*, url: str, root: Path) -> str | None:
    """The path, relative to `root` and with forward slashes, of the file a local address names inside it, or `None`."""
    try:
        resolved_uri = resolve_uri(url)
    except (DataUrlError, ValueError):
        # A malformed address names no file the function wrote: the address check refuses it.
        return None
    if not isinstance(resolved_uri, ResolvedLocalPath) or url.startswith(RETURNED_FILE_URL_PREFIX):
        return None
    try:
        local_path = Path(resolved_uri.path).resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    if not local_path.is_relative_to(root) or local_path == root:
        return None
    return local_path.relative_to(root).as_posix()


class _ReturnedFile(NamedTuple):
    """A file the function wrote, read once and judged: the very bytes that are stored."""

    data: bytes
    file_format: FileFormat


def returned_file_paths(*, content: StuffContent, pipe_code: str, output_concept_ref: str) -> list[str]:
    """The paths, in the call's directory of returned files, of the files an output names as written by its function.

    Raises:
        PipeFuncReturnedFileError: A reference names no plain path inside the directory (`is_plain_relative_path`). Only a
            function that forged the reference makes one, since `mark_returned_files` writes each one from a path inside
            the directory, so it is refused as the step's output, naming the field.
    """
    relative_paths: set[str] = set()
    for path, file_content in iter_every_file_content(value=content, path=(), with_search_sources=True):
        if not file_content.url.startswith(RETURNED_FILE_URL_PREFIX):
            continue
        relative_path = file_content.url.removeprefix(RETURNED_FILE_URL_PREFIX)
        if not is_plain_relative_path(path=relative_path):
            raise _refusal(
                reason="it names no file the function wrote in the directory its working memory gave",
                field=_field_of(path=path, attribute="url"),
                pipe_code=pipe_code,
                output_concept_ref=output_concept_ref,
            )
        relative_paths.add(relative_path)
    return sorted(relative_paths)


def is_plain_relative_path(*, path: str) -> bool:
    """Whether a path, with forward slashes, stays inside the directory it is relative to whatever the links in it.

    It does when it is neither empty nor absolute, no segment of it is empty, `.` or `..`, and it holds no backslash and
    no NUL character.
    """
    if "\\" in path or "\x00" in path:
        return False
    return all(segment not in {"", ".", ".."} for segment in path.split("/"))


async def store_returned_files(
    *,
    content: StuffContent,
    directory: Path | None,
    received: ReceivedFileAddresses,
    storage_provider: StorageProviderAbstract,
    storage_scope: str,
    limits: ReturnedFileLimits,
    pipe_code: str,
    output_concept_ref: str,
) -> None:
    """Check every address the output holds, and check and store each file the function wrote, changing the output in place.

    Every file content of the output, at any depth, the images of a `TextAndImagesContent` included, is a file the step
    received, left as it is, a file the function wrote in `directory`, which is checked, stored under
    `{storage_scope}/generated/`, and given its stored address, or a web address, kept and made its own public address.
    Every address is checked before any file is read, and every file before any is stored, so a refused output stores
    nothing.

    Args:
        content: The output the function returned, after `mark_returned_files` where the function ran in another process.
        directory: The call's directory of returned files on this host, or `None` when the code that ran the call brought
            none back, which refuses every file the function wrote.
        received: The addresses of the files the step received (`received_file_addresses`).
        storage_provider: The run's storage provider.
        storage_scope: The run's storage scope, under which the files are stored.
        limits: The most bytes one file, and all the files of the call, may hold.
        pipe_code: The step, which the refusal names.
        output_concept_ref: The concept of the step's output, which the refusal names.

    Raises:
        PipeFuncReturnedFileError: An address is neither received, nor a file the function wrote, nor a web address, a web
            address carries another public address than itself, or a file the function wrote is refused; `fields` names each
            field at fault.
        PipeFuncTransportError: The function wrote a file, and the code that ran it brought the call's directory back to
            no host that can store it.
        PipeFuncExecutionError: A file cannot be stored on a dry run.
    """
    if directory is not None:
        mark_returned_files(content=content, directory=directory)
    to_store: list[tuple[FileValuePath, FileContent, str]] = []
    refused_fields: list[str] = []
    for path, file_content in iter_every_file_content(value=content, path=(), with_search_sources=True):
        if file_content.url.startswith(RETURNED_FILE_URL_PREFIX):
            to_store.append((path, file_content, file_content.url.removeprefix(RETURNED_FILE_URL_PREFIX)))
        elif received.holds(url=file_content.url, public_url=file_content.public_url):
            continue
        elif _is_web_address(url=file_content.url):
            # A caller is shown the public address, so one that differs would show another file than the one a step reads.
            if file_content.public_url in {None, file_content.url}:
                file_content.public_url = file_content.url
            else:
                refused_fields.append(_field_of(path=path, attribute="public_url"))
        else:
            is_url_received = file_content.url in received.public_urls_by_url
            refused_fields.append(_field_of(path=path, attribute="public_url" if is_url_received else "url"))
    if refused_fields:
        listed = ", ".join(f"'{field}'" for field in refused_fields)
        msg = (
            f"The function of pipe '{pipe_code}' returned an address at {listed} that is neither the unchanged address of a file "
            "the step received in its declared inputs, nor a file the function wrote at a path its working memory's "
            "new_file_path gave, nor a well-formed http(s) address of ordinary length with no public address but itself"
        )
        raise PipeFuncReturnedFileError(msg, pipe_code=pipe_code, output_concept=output_concept_ref, fields=refused_fields)
    if not to_store:
        return
    if directory is None:
        msg = (
            f"The function of pipe '{pipe_code}' returned a file it wrote, and this deployment brings back no file a function "
            "returns from where it runs"
        )
        raise PipeFuncTransportError(msg)
    if not is_storage_scope_real(storage_scope=storage_scope):
        msg = f"The function of pipe '{pipe_code}' returned a file it wrote, which a dry run cannot store"
        raise PipeFuncExecutionError(msg)

    root = directory.resolve()
    judged_by_path: dict[str, _ReturnedFile] = {}
    named: list[tuple[FileContent, str, FileFormat]] = []
    total_bytes = 0
    for path, file_content, relative_path in to_store:
        field = _field_of(path=path, attribute="url")
        returned_file = judged_by_path.get(relative_path)
        if returned_file is None:
            returned_file = await RETURNED_FILE_THREADS.run(
                _judge_returned_file,
                content=file_content,
                root=root,
                relative_path=relative_path,
                field=field,
                limits=limits,
                total_bytes_before=total_bytes,
                pipe_code=pipe_code,
                output_concept_ref=output_concept_ref,
            )
            judged_by_path[relative_path] = returned_file
            total_bytes += len(returned_file.data)
        elif not _content_takes_format(content=file_content, file_format=returned_file.file_format):
            raise _refusal(
                reason=_content_class_refusal(content=file_content),
                field=field,
                pipe_code=pipe_code,
                output_concept_ref=output_concept_ref,
            )
        # Each content names the file in its own way, so each name is checked, even for a file two fields share.
        name, file_format = _returned_file_name(
            content=file_content,
            written_name=PurePosixPath(relative_path).name,
            file_format=returned_file.file_format,
            field=field,
            pipe_code=pipe_code,
            output_concept_ref=output_concept_ref,
        )
        named.append((file_content, name, file_format))

    # One file named two ways is stored once per name, so each address serves the name and type its content says.
    stored_by_key: dict[tuple[str, str, FileFormat], tuple[str, str | None]] = {}
    for (_, _, relative_path), (file_content, name, file_format) in zip(to_store, named, strict=True):
        stored_key = (relative_path, name, file_format)
        stored = stored_by_key.get(stored_key)
        if stored is None:
            stored = await _store_returned_file(
                data=judged_by_path[relative_path].data,
                name=name,
                file_format=file_format,
                storage_provider=storage_provider,
                storage_scope=storage_scope,
            )
            stored_by_key[stored_key] = stored
        file_content.url, file_content.public_url = stored
        file_content.mime_type = file_format.media_types[0]
        file_content.filename = name


def _field_of(*, path: FileValuePath, attribute: str) -> str:
    """The dotted path of a file content's attribute in the output: `url` for the output itself, `report.url` for a field."""
    rendered = format_file_value_path(path)
    return f"{rendered}.{attribute}" if rendered else attribute


def _refusal(*, reason: str, field: str, pipe_code: str, output_concept_ref: str) -> PipeFuncReturnedFileError:
    msg = f"The function of pipe '{pipe_code}' returned a file at '{field}' that is refused: {reason}"
    return PipeFuncReturnedFileError(msg, pipe_code=pipe_code, output_concept=output_concept_ref, fields=[field])


def _judge_returned_file(
    *,
    content: FileContent,
    root: Path,
    relative_path: str,
    field: str,
    limits: ReturnedFileLimits,
    total_bytes_before: int,
    pipe_code: str,
    output_concept_ref: str,
) -> _ReturnedFile:
    """Find, read and judge one file the function wrote: where it is, its size, its type and its macros.

    The file is read once, through no link, and never past the limits, and the bytes read are the ones judged and
    stored, so a file changed or grown after the function returned is never stored unjudged.

    Raises:
        PipeFuncReturnedFileError: The file is outside the directory or missing, too large, of no returnable type, holds
            macros, or is of a type its content cannot hold.
    """

    def refuse(*, reason: str) -> PipeFuncReturnedFileError:
        return _refusal(reason=reason, field=field, pipe_code=pipe_code, output_concept_ref=output_concept_ref)

    file_path = root / relative_path
    is_inside = False
    if is_plain_relative_path(path=relative_path):
        try:
            file_path = file_path.resolve()
            is_inside = file_path.is_relative_to(root) and file_path != root and file_path.is_file()
        except (OSError, RuntimeError, ValueError):
            is_inside = False
    reason: str
    if not is_inside:
        reason = "it names no file the function wrote in the directory its working memory gave"
        raise refuse(reason=reason)
    if isinstance(content, AudioContent):
        reason = _content_class_refusal(content=content)
        raise refuse(reason=reason)

    room_bytes = min(limits.max_file_bytes, limits.max_total_bytes - total_bytes_before)
    try:
        data = _read_at_most(path=file_path, nb_bytes=room_bytes + 1)
    except OSError as exc:
        reason = f"reading it failed ({type(exc).__name__})"
        raise refuse(reason=reason) from exc
    if len(data) > limits.max_file_bytes:
        reason = f"its size is past the limit of {limits.max_file_bytes:,} bytes for one file"
        raise refuse(reason=reason)
    if len(data) > room_bytes:
        reason = f"it takes the files the function returned past the limit of {limits.max_total_bytes:,} bytes for all of them"
        raise refuse(reason=reason)

    extension = _extension_of(name=clean_rendered_name(rendered=_given_name(content=content, written_name=file_path.name)))
    try:
        file_format = judge_returned_file_bytes(data=data, is_named_csv=extension == ".csv")
    except ReturnedFileTypeError as exc:
        reason = f"{exc.reason}. A function may return {describe_returnable_formats()}"
        raise refuse(reason=reason) from exc
    if not _content_takes_format(content=content, file_format=file_format):
        reason = _content_class_refusal(content=content)
        raise refuse(reason=reason)
    return _ReturnedFile(data=data, file_format=file_format)


def _read_at_most(*, path: Path, nb_bytes: int) -> bytes:
    """Read up to `nb_bytes` of a file, refusing to follow a link in place of it."""
    file_descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(file_descriptor, "rb") as file:
        return file.read(nb_bytes)


def _returned_file_name(
    *, content: FileContent, written_name: str, file_format: FileFormat, field: str, pipe_code: str, output_concept_ref: str
) -> tuple[str, FileFormat]:
    """The name a content gives a judged file, and the format it then holds: a text file is a CSV file when named so.

    Raises:
        PipeFuncReturnedFileError: The name holds a path, is too long, or has an extension disagreeing with the bytes.
    """

    def refuse(*, reason: str) -> PipeFuncReturnedFileError:
        return _refusal(reason=reason, field=field, pipe_code=pipe_code, output_concept_ref=output_concept_ref)

    name = _given_name(content=content, written_name=written_name)
    reason: str
    if "/" in name or "\\" in name or name.strip() in {".", ".."}:
        reason = "its name holds a path, where a plain file name such as 'filled.xlsx' is expected"
        raise refuse(reason=reason)
    cleaned_name = clean_rendered_name(rendered=name)
    extension = _extension_of(name=cleaned_name)
    if file_format in _TEXT_FORMATS:
        file_format = FileFormat.CSV if extension == ".csv" else FileFormat.TXT
    format_extensions = extensions_of_format(file_format=file_format)
    if extension is None:
        cleaned_name = f"{cleaned_name}{format_extensions[0]}" if cleaned_name else f"file{format_extensions[0]}"
    elif extension not in format_extensions:
        named_format = format_of_extension(extension=extension)
        named = describe_file_format(file_format=named_format) if named_format is not None else f"a '{extension}' file"
        reason = f"its name says it is {named}, and its bytes say it is {describe_file_format(file_format=file_format)}"
        raise refuse(reason=reason)
    if len(cleaned_name.encode("utf-8")) > MAX_FILE_NAME_BYTES:
        reason = f"its name is longer than {MAX_FILE_NAME_BYTES} bytes, the most a file name may hold"
        raise refuse(reason=reason)
    return cleaned_name, file_format


def _given_name(*, content: FileContent, written_name: str) -> str:
    """The name the function gave the file: the one its content carries, else the name it wrote it under."""
    # A lone surrogate, which a JSON string can carry, has no UTF-8 form and so cannot be part of a file's name.
    given = content.filename or written_name
    return given.encode("utf-8", errors="replace").decode("utf-8")


def _extension_of(*, name: str) -> str | None:
    """The name's extension, lowercase with its dot, when its last suffix is the extension of a format, else `None`.

    A suffix that names no format, such as the `.v2` of `budget.v2` or the `.2` of `budget v1.2`, is part of the name.
    """
    _, dot, suffix = name.rpartition(".")
    if not dot or not suffix or len(suffix) > _EXTENSION_LENGTH_MAX or not suffix.isascii() or not suffix.isalnum():
        return None
    extension = f".{suffix.lower()}"
    if not any(character.isalpha() for character in suffix) or not is_known_file_extension(extension=extension):
        return None
    return extension


def _content_takes_format(*, content: FileContent, file_format: FileFormat) -> bool:
    """Whether a content of this class may hold a file of this format: an image only an image, a document any of them."""
    if isinstance(content, AudioContent):
        return False
    if isinstance(content, ImageContent):
        return file_format in RETURNABLE_IMAGE_FORMATS
    return True


def _content_class_refusal(*, content: FileContent) -> str:
    if isinstance(content, AudioContent):
        return "a function may not return an audio file"
    return f"an Image holds an image file only, one of {describe_returnable_formats(formats=RETURNABLE_IMAGE_FORMATS)}"


async def _store_returned_file(
    *, data: bytes, name: str, file_format: FileFormat, storage_provider: StorageProviderAbstract, storage_scope: str
) -> tuple[str, str | None]:
    """Store the judged bytes of one file under the run's scope, as `{storage_scope}/generated/{hash}/{name}`.

    Returns:
        The stored address and the public address.
    """
    sha256_hex = hashlib.sha256(data).hexdigest()
    stored_name = path_safe_file_name(name=name, fallback="file", extension=_stored_extension(name=name, file_format=file_format))
    media_type = file_format.media_types[0]
    content_type = f"{media_type}; charset=utf-8" if file_format in _TEXT_FORMATS else media_type
    url = await storage_provider.store(
        data=data,
        key=f"{storage_scope}/{GENERATED_CONTENT_LEAF}/{sha256_hex[:16]}/{stored_name}",
        content_type=content_type,
        checksum_sha256_hex=sha256_hex,
    )
    public_url = await storage_provider.public_url(uri=url)
    return url, public_url


def _stored_extension(*, name: str, file_format: FileFormat) -> str:
    """The extension the stored name keeps: the name's own when it is one of the format's, else the format's first one."""
    extension = _extension_of(name=name)
    format_extensions = extensions_of_format(file_format=file_format)
    chosen = extension if extension in format_extensions else format_extensions[0]
    return chosen.removeprefix(".")


class ReturnedFilesCall(NamedTuple):
    """What the code running one call needs to handle the files its function returns.

    `received` is read before the function runs, since the function can change the contents of its memory.
    """

    directory: Path
    received: ReceivedFileAddresses
    output_concept_ref: str


@asynccontextmanager
async def returned_files_directory() -> AsyncGenerator[Path]:
    """A temporary directory where one call's function writes the files it returns, deleted on every path."""
    directory = Path(tempfile.mkdtemp(prefix="pipelex_pipe_func_returned_")).resolve()
    try:
        yield directory
    finally:
        try:
            await RETURNED_FILE_THREADS.run(shutil.rmtree, directory, ignore_errors=True)
        finally:
            # A cancellation withdraws a deletion no thread has taken yet: the files are then deleted here.
            shutil.rmtree(directory, ignore_errors=True)
