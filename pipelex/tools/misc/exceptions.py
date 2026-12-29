from enum import StrEnum
from pathlib import Path
from typing import Any, ClassVar, Self

import tomli
from mthds.protocol.problem.registry import CoreCode, InputTooLargeUnit
from typing_extensions import override

from pipelex.cogt.inference.error_classification import UserAction, UserActionKind
from pipelex.errors.error_code_declaration import ABSTRACT_ERROR, ErrorCodeDeclaration, ErrorCodeSet
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.methods.package_reason import MethodPackageReason
from pipelex.system.exceptions import ToolError


class ArgumentTypeError(ToolError):
    """Raised when a helper is handed a value of a type it does not take, which is a bug of its caller."""

    error_code = CoreCode.RUNTIME_UNEXPECTED


class JsonTypeError(ToolError):
    """Raised when a JSON document parses but its top level is not the type its reader expects.

    One helper serves several readers: a CLI inputs file is ``request.invalid`` (the default), a credentials
    file the configuration names is ``pipelex.config.invalid``, and a document the runtime wrote itself is
    ``runtime.unexpected``.
    """

    error_code = ErrorCodeSet(default=CoreCode.REQUEST_INVALID, others=(PipelexErrorCode.CONFIG_INVALID, CoreCode.RUNTIME_UNEXPECTED))


class FileTypeError(ToolError):
    """Raised when the type of a file cannot be identified from its bytes.

    An input file is ``input.file_type_unsupported`` (the default); bytes a provider returned are
    ``provider.response_invalid``, which the provider's raise site chooses.
    """

    error_code = ErrorCodeSet(default=CoreCode.INPUT_FILE_TYPE_UNSUPPORTED, others=(CoreCode.PROVIDER_RESPONSE_INVALID,))


class DeclaredMediaTypeError(ToolError):
    """Raised when a declared media type is not one media type: a bare `type/subtype` with optional `;` parameters.

    A validation error of `declared_media_type`: the input boundary turns it into the caller's error, naming the input
    and the field that declared it. The message never quotes the declared value, which is a caller's content.
    """

    error_code = CoreCode.INPUT_FILE_UNREADABLE

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"reason": "its declared media type is not one media type", "input": None, "file_type": None}


class ContextProviderError(ToolError):
    """Base of the errors a context provider raises when it cannot give a variable's value."""

    error_code: ClassVar[ErrorCodeDeclaration] = ABSTRACT_ERROR

    def __init__(self, message: str, variable_name: str):
        super().__init__(message=message)
        self.variable_name = variable_name


class TomlError(ToolError):
    """Raised when a TOML document does not parse.

    Most TOML the runtime reads is its own configuration, so the default is ``pipelex.config.syntax``. A raise
    or catch site that reads a caller's request file chooses ``request.malformed``, and one that reads a
    method's file chooses ``method.syntax``.
    """

    error_code = ErrorCodeSet(default=PipelexErrorCode.CONFIG_SYNTAX, others=(CoreCode.REQUEST_MALFORMED, CoreCode.METHOD_SYNTAX))

    def __init__(self, message: str, doc: str, pos: int, lineno: int, colno: int, *, path: Path | None = None):
        super().__init__(message)
        self.doc = doc
        self.pos = pos
        self.lineno = lineno
        self.colno = colno
        # The file the document was read from, when it was read from one: a refusal names that file, never a guess.
        self.path = path

    @override
    def problem_params(self) -> dict[str, Any]:
        # The parser's own words, which name a position in the document and never its text.
        return {"reason": self.message, "finding": self.message, "line": self.lineno, "column": self.colno}

    @classmethod
    def from_tomli_error(cls, exc: tomli.TOMLDecodeError) -> Self:
        return cls(message=exc.msg, doc=exc.doc, pos=exc.pos, lineno=exc.lineno, colno=exc.colno)


class RemoteFileFetchError(ToolError):
    """A remote file an input or a pipe referenced could not be fetched.

    Raised where the fetch happens — inside the operator that consumes the resource, the
    one honest test that a URL serves what it claims to. The message names what the server or
    the network said (an HTTP status, a refused connection, a timeout), and never the URL, which
    is the run's data, nor a resolved address; it reaches the operator's diagnostics, the caller
    reading the sentence its code renders.

    A server that answered but would not serve the file is ``input.file_unreadable`` (the
    default); a timeout or a refused connection, which a retry may get past, is
    ``input.url_unreachable``; a file a provider's answer pointed at is
    ``provider.response_invalid``, which the provider's raise site chooses.

    The URL's host, what went wrong, and the input it belongs to are facts the error holds, not parameters
    its raise site gives: a catch site can choose another code for it, and the problem takes each fact only
    for a code that declares it, so ``input.url_unreachable`` takes the host, ``input.file_unreadable`` the
    reason, and ``provider.response_invalid``, which declares none of them, is given no parameter it would
    refuse. The reason says what the server or the network answered, an HTTP status or the class of the
    request's failure, never the URL. The fetch does not know the input; a catch site that does, such as an
    extract worker, names it with :meth:`with_input`.
    """

    error_code = ErrorCodeSet(
        default=CoreCode.INPUT_FILE_UNREADABLE,
        others=(CoreCode.INPUT_URL_UNREACHABLE, CoreCode.PROVIDER_RESPONSE_INVALID),
    )
    user_action = UserAction(
        kind=UserActionKind.CHANGE_INPUT,
        detail="Check that the URL serves the file to a plain HTTP client, or upload the file and reference it instead.",
    )

    def __init__(self, message: str, *, host: str | None = None, reason: str | None = None):
        super().__init__(message)
        # The host of the URL that could not be fetched, `None` when the URL names none the parser can read.
        self.host = host
        # What the server or the network answered, such as `the server answered HTTP 404`, never naming the URL.
        self.reason = reason
        # The input the URL belongs to, as a caller writes it, which the catch site that knows it gives.
        self.input_name: str | None = None

    def with_input(self, *, input_name: str) -> Self:
        """Name, where it is caught, the input whose URL could not be fetched.

        Returns:
            This error, so that the catch site can re-raise it.
        """
        self.input_name = input_name
        return self

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"host": self.host, "reason": self.reason, "input": self.input_name}


class RemoteFileSizeBound(StrEnum):
    """Which of a fetch's two bounds a body passed: what it decodes to, or the compressed bytes the server sent."""

    DECODED = "decoded"
    COMPRESSED = "compressed"


class RemoteFileTooLargeError(RemoteFileFetchError):
    """A remote file is past the most bytes a fetch reads, so its body was not read, or not read to its end.

    The fetch refuses a response whose declared ``Content-Length`` already passes its bound before reading any of its
    body, and stops reading one that passes it as it streams, counting the bytes once decoded in bounded steps, so a
    compressed body is refused one byte past the cap, for what it expands to. ``bound`` says which bound fired, and
    ``limit`` and ``size`` are in its unit: for :attr:`RemoteFileSizeBound.DECODED`, the cap and the declared or decoded
    length; for :attr:`RemoteFileSizeBound.COMPRESSED`, the most compressed bytes the fetch accepts for that cap and the
    compressed length declared or received, which is how input that decodes to little or nothing is stopped.

    A file an input or a pipe referenced is ``input.too_large`` (the default), which takes the input, the limit and the
    size; a file a provider's answer pointed at is ``provider.response_invalid``, which the provider's catch site
    chooses and which declares none of them. Being a :class:`RemoteFileFetchError`, it is caught wherever a failed
    download is, and a fallback that keeps a remote URL rather than its bytes keeps it here too.
    """

    error_code = ErrorCodeSet(default=CoreCode.INPUT_TOO_LARGE, others=(CoreCode.PROVIDER_RESPONSE_INVALID,))
    user_action = UserAction(
        kind=UserActionKind.CHANGE_INPUT,
        detail="Use a smaller file, or raise [runtime.network] max_fetch_bytes if you run the runtime yourself.",
    )

    def __init__(self, message: str, *, limit: int, size: int, bound: RemoteFileSizeBound):
        super().__init__(message)
        # The most bytes the fetch reads, in the unit of `bound`.
        self.limit = limit
        # The length the response declared, or the bytes read when the read stopped, past `limit`.
        self.size = size
        # Which bound fired: the decoded bytes, or the compressed bytes received.
        self.bound = bound

    @override
    def problem_params(self) -> dict[str, Any]:
        return {**super().problem_params(), "limit": self.limit, "size": self.size, "unit": InputTooLargeUnit.BYTES}


class RemoteFilePastHostBoundError(RemoteFileFetchError):
    """A remote file is past the most bytes the host lets the download of its URL take, and within what a fetch reads.

    The host sets that bound for one URL (:func:`pipelex.tools.misc.fetched_byte_bounds.bounding_fetched_bytes`), usually
    from the length the server gave when asked, so the server sent more than it had said. It is deliberately not a
    :class:`RemoteFileTooLargeError`: the file is not too large for the runtime, and a host that catches this one can give
    the download more room.

    It is ``input.url_unreachable`` (the default), which invites a retry: a file that changed between the two requests may
    pass at the next attempt, for which the host sets its bound again. A file a provider's answer pointed at is
    ``provider.response_invalid``, which the provider's catch site chooses.
    """

    error_code = ErrorCodeSet(default=CoreCode.INPUT_URL_UNREACHABLE, others=(CoreCode.PROVIDER_RESPONSE_INVALID,))
    user_action = UserAction(
        kind=UserActionKind.WAIT_AND_RETRY,
        detail="Try again, or upload the file and reference it instead: its server sent more bytes than expected.",
    )

    def __init__(self, message: str, *, host: str | None, limit: int, size: int):
        super().__init__(message, host=host)
        # The most bytes the host lets the download take, once decoded.
        self.limit = limit
        # The length the response declared, or the bytes received when the read stopped, compressed ones for a compressed
        # body stopped by what it sent rather than by what it decodes to.
        self.size = size


class SemVerError(ToolError):
    """Raised when a version or a version constraint a method package declares does not parse."""

    error_code = CoreCode.METHOD_PACKAGE_INVALID

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"reason": MethodPackageReason.VERSION_INVALID}


class UrlSyntaxError(ToolError, ValueError):
    """Raised when a URL is not a well-formed http(s) URL, checked without touching the network.

    Also a ``ValueError``, which the input checks that call it catch to name the input.
    """

    error_code = CoreCode.INPUT_INVALID


class LocalFileMissingError(ToolError, ValueError):
    """Raised when a local path a value points at names no file.

    Also a ``ValueError``, which the pipe's input check that calls it catches to name the input.
    """

    error_code = CoreCode.INPUT_REFERENCE_NOT_FOUND


class UnsupportedImageMimeTypeError(ToolError, ValueError):
    """Raised when a MIME type is not one of the image formats Pipelex reads and writes.

    An input's image is ``input.file_type_unsupported`` (the default); an image a provider returned is
    ``provider.response_invalid``, which the provider's raise site chooses. Also a ``ValueError``, since the
    check also runs inside a pydantic validator.
    """

    error_code = ErrorCodeSet(default=CoreCode.INPUT_FILE_TYPE_UNSUPPORTED, others=(CoreCode.PROVIDER_RESPONSE_INVALID,))
