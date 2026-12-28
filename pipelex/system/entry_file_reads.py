"""What the run's setup learned of each file the caller gave, which every later check of the run reads.

A file the caller gave is read once, at the run's setup, and judged there against the file formats of its entry slot and
of the step slots certain to receive it (`pipelex.pipeline.input_normalizer`). The type that read decided is the one the
file is judged on for the rest of the run: a data URL's header outranks its bytes, but once the setup relocated the file
to storage, a later read finds only the bytes, and the type identification stamped on it, so a step judging the file
again on that read could reverse the setup's verdict. Each file the caller gave is recorded here by its URL as the run
carries it, once the setup prepared it, with the type its read decided, and a later judgment of the same URL reuses
that type rather than read the file again.

The record also says which files are the caller's: a file a step refuses that is not here was produced by an earlier
step of the method, so the refusal is the method's, not the caller's (`pipelex.pipe_machinery.received_file_formats`).

It rides the run's metadata, so it crosses a process boundary with the run, as a host runtime's activities need it. A
URL is recorded by its digest, so a data URL kept inline is not carried twice.
"""

import hashlib
from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict
from typing_extensions import override


def entry_file_url_digest(*, url: str) -> str:
    """The digest a file's URL is recorded by: its SHA-256, in lowercase hexadecimal.

    Any string has one, a URL holding a lone surrogate included, which no fetch can be made of and UTF-8 cannot encode:
    such a URL is refused by whatever reads the file, never by what only names it.
    """
    return hashlib.sha256(url.encode("utf-8", errors="surrogatepass")).hexdigest()


class EntryFileRead(BaseModel):
    """One file the caller gave, by the digest of its URL as the run carries it, and what the setup's read decided."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    url_digest: str
    """The SHA-256 of the file's URL once the setup prepared it, a relocated file's storage URI included."""
    is_read: bool
    """Whether the setup read the file's bytes: `False` for a file given by an http(s) address, which the step that
    fetches it judges."""
    media_type: str | None = None
    """The type the setup's read decided for the file, `None` when it read nothing or the type stayed unknown."""


class EntryFileReads:
    """The files the caller gave, looked up by URL. A run makes it once (`RunMetadata.entry_files`), never once per pipe.

    Args:
        reads: The run's record, `None` when the run's setup recorded none, such as a pipe run without a run's setup, whose
            files are all taken for the caller's.
    """

    def __init__(self, *, reads: Sequence[EntryFileRead] | None) -> None:
        self._reads = {read.url_digest: read for read in reads} if reads is not None else None

    @override
    def __eq__(self, other: object) -> bool:
        """Two lookups of the same record are equal, so two equal run metadata stay equal with the lookup each keeps."""
        return isinstance(other, EntryFileReads) and self._reads == other._reads

    __hash__ = None  # type: ignore[assignment]

    def read_of(self, *, url: str) -> EntryFileRead | None:
        """The setup's read of the file the caller gave at this URL, `None` for a file the caller did not give."""
        if self._reads is None:
            return None
        return self._reads.get(entry_file_url_digest(url=url))

    def is_callers(self, *, url: str) -> bool:
        """Whether the file at this URL is one the caller gave, which every file is when the setup recorded none."""
        if self._reads is None:
            return True
        return entry_file_url_digest(url=url) in self._reads
