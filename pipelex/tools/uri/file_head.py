"""What reading a file's first bytes learned, as the content generator's `read_file_heads` leaf answers it.

Kept apart from the reader (`pipelex.tools.uri.file_heads`), which fetches addresses, so the content generator's protocol
names the answer without importing the I/O behind it.
"""

import base64

from pydantic import BaseModel, ConfigDict


class FileHead(BaseModel):
    """What reading a file's first bytes learned: the bytes, and the media type the read reports.

    A frozen model, so a host runtime carries a list of them back across its activity boundary. The bytes ride as base64,
    which every payload converter carries as text.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    head_base64: str = ""
    """The file's first bytes, base64-encoded; empty when the read failed."""
    recorded_media_type: str | None = None
    """The media type a stored object's provider recorded for it, as its bare type, `None` for a local file. It ranks as a
    declaration, below the bytes (`pipelex.core.concepts.file_format_sites.deciding_media_type`)."""
    read_media_type: str | None = None
    """The media type the read itself learned, as its bare type: an address's `Content-Type`, `None` for a stored or a
    local file. It outranks the bytes."""
    read_failure: str | None = None
    """Why the read failed, `None` when it learned the head: a check refuses a file it could not read."""

    @property
    def head(self) -> bytes:
        return base64.b64decode(self.head_base64)

    @classmethod
    def make(cls, *, head: bytes, recorded_media_type: str | None, read_media_type: str | None = None) -> "FileHead":
        return cls(head_base64=base64.b64encode(head).decode("ascii"), recorded_media_type=recorded_media_type, read_media_type=read_media_type)

    @classmethod
    def make_failed(cls, *, read_failure: str) -> "FileHead":
        return cls(read_failure=read_failure)
