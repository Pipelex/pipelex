import base64
from enum import StrEnum
from typing import Annotated, Literal, Union

from pydantic import BaseModel, Field, field_validator
from typing_extensions import override

from pipelex.tools.misc.attribute_utils import AttributePolisher
from pipelex.tools.misc.filetype_utils import (
    UNKNOWN_FILE_TYPE,
    FileType,
    detect_file_type_from_base64,
    detect_file_type_from_bytes,
    guess_file_type_from_bytes,
    mime_type_to_extension,
)
from pipelex.tools.misc.http_utils import URL_MAX_LENGTH
from pipelex.tools.uri.resolved_uri import ResolvedUri
from pipelex.tools.uri.uri_resolver import describe_uri, resolve_uri


class PromptImageDetail(StrEnum):
    HIGH = "high"
    LOW = "low"
    AUTO = "auto"

    @property
    def as_openai_detail(self) -> Literal["high", "low", "auto"]:
        match self:
            case PromptImageDetail.HIGH:
                return "high"
            case PromptImageDetail.LOW:
                return "low"
            case PromptImageDetail.AUTO:
                return "auto"


class PromptImageUri(BaseModel):
    """A prompt image specified by URI (path, URL, storage URI, or data URL).

    ``input_name`` is the input the image came from, as a caller writes it (``photos[2]``), when the prompt reads it
    from one: a fetch of its URL that fails names that input, since the failure never names the URL, which is the
    run's data.
    """

    kind: Literal["uri"] = "uri"
    uri: str
    mime_type: str | None = None
    input_name: str | None = None

    @field_validator("uri", mode="before")
    @classmethod
    def validate_uri(cls, uri: str) -> str:
        if len(uri) > URL_MAX_LENGTH:
            msg = f"URI is too long: {uri[:100]}..."
            raise ValueError(msg)
        return uri

    @property
    def resolved(self) -> ResolvedUri:
        """The URI resolved to a typed ResolvedUri, on each read.

        It is not cached on the instance: a host runtime's data converter encodes a model from its instance `__dict__`,
        where a cached resolution, a base64 data URL's whole payload included, would travel beside the URI.
        """
        return resolve_uri(self.uri)

    @override
    def __str__(self) -> str:
        truncated_uri = AttributePolisher.get_truncated_value(value=self.uri)
        return f"PromptImageUri(uri={truncated_uri!r})"

    @override
    def __format__(self, format_spec: str) -> str:
        return self.__str__()

    def short_description(self) -> str:
        """Return a short description of the image."""
        return f"{describe_uri(self.uri)}: {self.uri[:100]}"

    def get_image_type(self) -> str:
        """Get the image type (extension) from stored mime_type.

        Returns:
            File extension (e.g., "png", "jpeg") or UNKNOWN_FILE_TYPE if mime_type is not set.
        """
        if self.mime_type:
            return mime_type_to_extension(self.mime_type)
        return UNKNOWN_FILE_TYPE

    def known_mime_type(self) -> str | None:
        """The MIME type this image is known to have, without loading it: the one run setup stamped, if any."""
        return self.mime_type


class PromptImageBase64(BaseModel):
    """A prompt image as base64-encoded string.

    ``input_name`` is the input the image came from, as for a :class:`PromptImageUri`, which a backend's refusal of it names.
    """

    kind: Literal["base64"] = "base64"
    base64_data: str
    input_name: str | None = None

    def get_file_type(self) -> FileType:
        return detect_file_type_from_base64(self.base64_data)

    def get_mime_type(self) -> str:
        return self.get_file_type().mime

    def get_decoded_bytes(self) -> bytes:
        return base64.b64decode(self.base64_data)

    def known_mime_type(self) -> str | None:
        """The MIME type the bytes identify, or `None` when they identify none or do not decode."""
        try:
            raw_bytes = self.get_decoded_bytes()
        # Bad padding raises a `binascii.Error`, and a character outside ASCII a plain `ValueError`, of which the first is a kind.
        except ValueError:
            return None
        file_type = guess_file_type_from_bytes(raw_bytes=raw_bytes)
        return file_type.mime if file_type else None

    @override
    def __str__(self) -> str:
        truncated_base64 = AttributePolisher.get_truncated_value(value=self.base64_data)
        return f"PromptImageBase64(base64_data={truncated_base64!r})"

    @override
    def __repr__(self) -> str:
        return self.__str__()

    @override
    def __format__(self, format_spec: str) -> str:
        return self.__str__()

    def short_description(self) -> str:
        """Return a short description of the image."""
        return f"base64: {self.base64_data[:100]}..."


class PromptImageBinary(BaseModel):
    """A prompt image as raw binary bytes.

    ``input_name`` is the input the image came from, as for a :class:`PromptImageUri`, which a backend's refusal of it names.
    """

    kind: Literal["binary"] = "binary"
    raw_bytes: bytes
    input_name: str | None = None

    def get_file_type(self) -> FileType:
        return detect_file_type_from_bytes(self.raw_bytes)

    def get_mime_type(self) -> str:
        return self.get_file_type().mime

    def known_mime_type(self) -> str | None:
        """The MIME type the bytes identify, or `None` when they identify none."""
        file_type = guess_file_type_from_bytes(raw_bytes=self.raw_bytes)
        return file_type.mime if file_type else None

    @override
    def __str__(self) -> str:
        return "PromptImageBinary(raw_bytes=...)"

    @override
    def __repr__(self) -> str:
        return self.__str__()

    def short_description(self) -> str:
        """Return a short description of the image."""
        return f"binary: {self.raw_bytes[:50].hex()}..."


PromptImage = Annotated[
    Union[PromptImageUri, PromptImageBase64, PromptImageBinary],
    Field(discriminator="kind"),
]
