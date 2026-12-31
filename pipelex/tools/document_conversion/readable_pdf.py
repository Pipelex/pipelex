"""The PDF a step reads in place of an Office file, and where that PDF is kept.

**Where a PDF is kept.** Beside its source when the source is in storage, at `<source stem>--<source
extension>--printed-pages.pdf` in the source's own directory, the extension lowercased, such as
`report--docx--printed-pages.pdf` beside `report.docx`: the key the platform's preview worker writes (`pdf_key_of` in
pipelex-server's `pipelex_shared.domain.doc_conversions`), so a file converted for its preview is not converted again
for a run, nor the other way round. A source outside storage, an http(s) URL, a local path or a data URL, has no key to
stand beside: its PDF goes under the run's storage scope, named by the source's SHA-256 and format key, `<storage
scope>/<sha256>--<format key>--printed-pages.pdf`, so every step of the run that reads the same file converts it once,
and a purge of the run erases it.

**Why the names take that shape.** A kept PDF is an address a model reads, so it obeys the storage-URI grammar the
hosted plane's readers hold every `pipelex-storage://` key to, as a kept audio conversion does
(`pipelex.tools.audio_conversion.readable_audio`): a filename is a path-safe stem and one alphanumeric extension, so the
source's extension moves into the stem. A source whose filename is not of that form, which no hosted key is, has its PDF
named by the SHA-256 of that filename instead, still beside it. The PDF is therefore a readable file of its directory,
and what tells it from the files a run made or was given is its metadata.

**What a kept PDF carries.** The object metadata `converter-version` and `export-options: printed-pages`, written with
the PDF, create-only. A kept PDF is reused whatever its version, and the version is what the trace records.
"""

import hashlib
import re
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from pipelex.tools.document_conversion.document_converter_protocol import EXPORT_OPTIONS_PRINTED_PAGES

# What joins the parts of a kept PDF's stem, as in a kept audio conversion's.
_PDF_KEY_JOINER = "--"
# How every kept PDF's name ends: the export it is, then its extension.
_PDF_KEY_ENDING = f"{_PDF_KEY_JOINER}{EXPORT_OPTIONS_PRINTED_PAGES}.pdf"
# The storage-URI grammar a kept PDF's filename obeys: a path-safe stem and one alphanumeric extension.
_PATH_SAFE_STEM = re.compile(r"[A-Za-z0-9_-]+")
_ALPHANUMERIC_EXTENSION = re.compile(r"[A-Za-z0-9]+")


class PdfOrigin(StrEnum):
    """Whether a step's PDF was found kept beside its source, or made by a conversion the step ran."""

    KEPT = "kept"
    MADE = "made"


class ReadablePdf(BaseModel):
    """The PDF a step reads in place of an Office file, and what a trace says about it.

    It crosses a process boundary on a host runtime, from the leaf that converts back to the step, so it carries the
    PDF's URI and never its bytes.
    """

    model_config = ConfigDict(frozen=True)

    pdf_uri: str
    """The `pipelex-storage://` URI of the PDF."""
    origin: PdfOrigin = Field(strict=False)
    converter_name: str | None
    """The backend that made the PDF, `gotenberg` or `soffice`; None for a kept PDF, whose metadata does not name it."""
    converter_version: str | None
    """The `converter-version` the PDF is stamped with; None for a kept PDF a provider keeping no metadata holds."""
    page_count: int = Field(ge=0)
    """The PDF's number of pages, what a step reading it is billed on."""
    conversion_seconds: float | None
    """How long the conversion took, None when the PDF was kept."""


def pdf_key_of(*, source_key: str) -> str:
    """The key of the PDF of the source at `source_key`: beside it, `<source stem>--<source extension>--printed-pages.pdf`.

    The extension is lowercased: `org/assets/report.DOCX` has its PDF at `org/assets/report--docx--printed-pages.pdf`. A
    source filename that is not a path-safe stem and one alphanumeric extension is replaced in the stem by its SHA-256,
    so the key still obeys the storage-URI grammar and is still the same for the same source. The same rule as the
    platform's `pdf_key_of`, so the runtime and the preview worker read and write one object.
    """
    directory, slash, source_filename = source_key.rpartition("/")
    source_stem, dot, source_extension = source_filename.rpartition(".")
    stem_head: str
    if dot and _PATH_SAFE_STEM.fullmatch(source_stem) and _ALPHANUMERIC_EXTENSION.fullmatch(source_extension):
        stem_head = f"{source_stem}{_PDF_KEY_JOINER}{source_extension.lower()}"
    else:
        stem_head = hashlib.sha256(source_filename.encode()).hexdigest()
    return f"{directory}{slash}{stem_head}{_PDF_KEY_ENDING}"


def scoped_pdf_key(*, storage_scope: str, source_sha256: str, format_key: str) -> str:
    """The key of the PDF of a source outside storage, under the run's scope: `<scope>/<sha256>--<format key>--printed-pages.pdf`."""
    return f"{storage_scope}/{source_sha256}{_PDF_KEY_JOINER}{format_key.lower()}{_PDF_KEY_ENDING}"
