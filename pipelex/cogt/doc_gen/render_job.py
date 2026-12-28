"""The contract between Pipelex and a document engine: a render job in, the file's bytes out.

A `PipeDocGen` step runs in two stages. The compose stage renders the templates and builds the layout tree,
and it is pure. The print stage hands its result to an engine, as a `RenderJob`, and stores the bytes the
engine returns. An engine is the worker of a `doc_gen` model (`DocGenWorkerAbstract`), registered through
the plugin registrar's `add_inference_backend`, and the Pipelex document generation plugin registers its own
from outside this repository, so this module and the worker are that plugin's contract with Pipelex:
everything an engine needs arrives as plain data in the job, and the one thing it reads from outside the job,
a file the document names (an image, a stylesheet), it reads through the `RenderResources` it is handed, which
applies the run's read scope and returns the file as a `LoadedResource`, its bytes with the media type its source
gives it. The job never carries a Pipelex object, so an ordinary Pipelex release does not break an
engine; changing this module is a change of the plugin contract, versioned by `PLUGIN_API_VERSION`.

A relative URL in an HTML document names a file of its template's method tree, such as the logo beside the template or
the font a stylesheet beside it names. An engine resolves it as HTML and CSS resolve one, by joining it to the URL of the
file that holds it: the job's `base_url` for the document's own URLs, and a stylesheet's URL for the URLs the stylesheet
holds. That base lies under `METHOD_FILE_URL_PREFIX`, a host no network serves, and an engine reads a URL it joined under
it through `RenderResources.load`, like any other, which finds the file in the method tree and never on a disk
(`pipelex.cogt.doc_gen.method_file_urls`).
"""

from typing import Any, Protocol, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from pipelex.cogt.doc_gen.doc_gen_format import DocGenFormat, DocGenSource
from pipelex.cogt.doc_gen.layout_tree import LayoutDocument
from pipelex.cogt.doc_gen.sheet_range import SheetRangeFill
from pipelex.cogt.doc_gen.table_fill import CellPolicy, TableFill, sheet_range_refusal, table_match_refusal

#: The start of every URL that names a file of a document's method tree: the job's `base_url`, and every URL an engine
#: joins to it, such as a stylesheet's and the URLs it holds. Its host is in the `.invalid` domain, which RFC 2606
#: reserves for names that never resolve, so no URL under it is ever fetched: an engine hands one to
#: `RenderResources.load`, which reads the file it names from the method tree.
METHOD_FILE_URL_PREFIX = "https://method-files.pipelex.invalid/"


def is_method_file_url(*, url: str) -> bool:
    """Whether `url` lies under `METHOD_FILE_URL_PREFIX`, where it names a file of a document's method tree.

    A URL's scheme and host are compared without regard to letter case, as URLs compare them. Every check of the prefix
    goes through here, so an engine, the job's validation and the reads agree on which URLs it covers.
    """
    return url[: len(METHOD_FILE_URL_PREFIX)].lower() == METHOD_FILE_URL_PREFIX


class RenderJob(BaseModel):
    """Everything an engine needs to print one document, as plain data.

    Exactly one payload is set, the one the source names: `layout` for `DocGenSource.LAYOUT`, `html` for
    `DocGenSource.HTML`, and `template` with `data` for `DocGenSource.TEMPLATE_FILE`.

    `base_url` is set only for HTML, when its template belongs to a method tree: an engine joins every relative URL of
    the document to it, and reads what it joined through `RenderResources.load`. Without it, a relative URL in the
    document names no file.

    `table_fill` says how the template file's Tables are filled, and is `replace` for every other source. A fill other
    than `replace` reaches only an engine whose model declares it (`TableFill.engine_capability`). It applies to the
    Tables a list of records fills; a single value fills its named cell as under every fill.

    Under `update`, which an engine declares as `table_update`, the job also carries how a record finds its row,
    `match_on` or `match_row`, exactly one of them, and `cells`, always set; under any other fill it carries none of the
    three. An engine that declares `table_update` honours these rules, for every Table a list of records fills:

    - **Each record is written into the one row it matches**, and no row is added, removed or moved. With `match_on`,
      the Table's key is the columns whose headers match those fields, compared as every header is
      (`pipelex.cogt.doc_gen.header_matching`), and a record matches the row whose key cells equal its key fields. With
      `match_row`, that field of the record holds the row's position among the Table's data rows, one for the first, as
      Pipelex's spreadsheet reader counts it (`pipelex.tools.tabular`). The fields a record is matched by are not written.
    - **Every record of a filled Table's list carries the matching fields.** A Table filled from a list whose records
      lack a `match_on` field, or the `match_row` field, fails the fill, and the engine's template checker reports it
      as an error. The method's load holds only some list of the step's data to those fields, since only the engine
      knows which list fills which Table.
    - **Nothing is written unless every record matches exactly one row.** The engine matches every record before it
      writes any cell, and fails the fill when a key appears twice in the Table, when a record matches no row, or when
      two records match the same row. A record whose `match_on` value is null, or whose `match_row` value is null, not a
      whole number, or outside 1 to the number of the Table's data rows, matches no row, and so fails the fill.
    - **A null means "nothing produced"**: the cell is left as it was. This is the opposite of the other fills, where a
      null empties what the template holds.
    - **`cells` says which cells may be written.** Under `fill_empty`, only an empty cell is written, and a non-empty
      cell holding a different value is a conflict that fails the fill; a cell already holding the value is left alone.
      Under `overwrite`, every cell a non-null field matches is written.
    - **A formula cell, and every cell of a calculated column, is never written**, under either policy.
    - **A failure names the Table, the column and the row's key or position, and never a cell's value**, which is the
      run's data.

    Under `append` or `update`, the job may carry `sheet_range`, a range on a sheet holding no Table that one list of the
    step's data fills, which reaches only an engine whose model declares `sheet_range`. An engine that declares it
    honours these rules:

    - **The range is the shared finder's.** The engine resolves it with `pipelex.cogt.doc_gen.sheet_range`
      (`resolve_sheet_range`), the function Pipelex's spreadsheet reader resolves it with, so the rows an update
      matches by `match_row` are the rows a `PipeStructure` read of the same sheet numbered. A worksheet holding one
      Table is that Table's range, and the finder's refusals fail the fill, naming the sheet and the cell.
    - **The list named fills the range and no Table.** `sheet_range.list` is the list's path in `data`, and that list is
      taken out of the binding of lists to Tables by name, so a Table sharing its name is not filled from it too.
    - **The fills work as on a Table, on the range's rows.** The append writes after the last data row, a cell in the
      way failing it, a totals line directly under the data included; the update writes into the rows the records
      match, never into a cell holding a formula.

    The template file's bytes are the method's file or a file the run supplied as one of its inputs, which the engine
    cannot tell apart and need not: `template_name` names it for messages either way, the file as the method names it,
    such as `invoice.xlsx`, or the input, such as `the input 'workbook'`, and never the name of a file the run supplied.
    """

    model_config = ConfigDict(extra="forbid", ser_json_bytes="base64", val_json_bytes="base64")

    format: DocGenFormat = Field(strict=False)
    source: DocGenSource = Field(strict=False)
    filename: str = Field(description="The file's name, suffix included, such as 'invoice-INV-2026-0142.pdf'")
    title: str = Field(description="The document's title, for a running header and the file's metadata")
    layout: LayoutDocument | None = Field(default=None, description="The auto-layout of the step's inputs")
    html: str | None = Field(default=None, description="The step's HTML template, rendered against its inputs")
    template: bytes | None = Field(default=None, description="The template file's bytes")
    template_name: str | None = Field(
        default=None,
        description="The template file as the method names it, or the input that supplies it as `the input 'workbook'`, for messages",
    )
    table_fill: TableFill = Field(
        default=TableFill.REPLACE,
        strict=False,
        description="How the template file's Tables are filled: `replace` their rows, `append` after them, or `update` the rows records match",
    )
    match_on: list[str] | None = Field(
        default=None,
        description="Under `update`, the fields of the records whose columns are the Table's key; None under any other fill",
    )
    match_row: str | None = Field(
        default=None,
        description="Under `update`, the field of the records holding the row's position among the Table's data rows; None under any other fill",
    )
    cells: CellPolicy | None = Field(
        default=None,
        strict=False,
        description="Under `update`, which cells of a matched row may be written: `fill_empty` or `overwrite`; None under any other fill",
    )
    sheet_range: SheetRangeFill | None = Field(
        default=None,
        description="Under `append` or `update`, the range on a sheet holding no Table that one list fills; None for Tables alone",
    )
    data: dict[str, Any] = Field(
        default_factory=dict,
        description="The step's inputs as plain data, by input name: what a template file is filled with",
    )
    base_url: str | None = Field(
        default=None,
        description=(
            "The URL a relative URL of the HTML is joined to, under METHOD_FILE_URL_PREFIX: where the template sits in its "
            "method tree. None when the document has no template of a method tree"
        ),
    )

    def _carries_payload_of(self, *, source: DocGenSource) -> bool:
        match source:
            case DocGenSource.LAYOUT:
                return self.layout is not None
            case DocGenSource.HTML:
                return self.html is not None
            case DocGenSource.TEMPLATE_FILE:
                return self.template is not None

    @model_validator(mode="after")
    def validate_payload(self) -> Self:
        payloads = {source: self._carries_payload_of(source=source) for source in DocGenSource}
        if not payloads[self.source]:
            msg = f"A render job {self.source.desc} carries its payload: the '{self.source}' one is missing."
            raise ValueError(msg)
        extra_payloads = [str(source) for source, is_set in payloads.items() if is_set and source != self.source]
        if extra_payloads:
            msg = f"A render job {self.source.desc} carries only its own payload, not the {', '.join(extra_payloads)} one."
            raise ValueError(msg)
        if not self.table_fill.is_replace and not self.source.fills_template_file:
            msg = f"A render job {self.source.desc} fills no Table of a template file, so it cannot {self.table_fill.desc}."
            raise ValueError(msg)
        match_refusal = table_match_refusal(table_fill=self.table_fill, match_on=self.match_on, match_row=self.match_row, cells=self.cells)
        if match_refusal is not None:
            msg = f"A render job cannot match its records to rows this way: {match_refusal}."
            raise ValueError(msg)
        range_refusal = sheet_range_refusal(table_fill=self.table_fill, sheet_range=self.sheet_range)
        if range_refusal is not None:
            msg = f"A render job cannot fill a range on a sheet this way: {range_refusal}."
            raise ValueError(msg)
        if self.base_url is not None:
            if not self.source.is_html:
                msg = f"A render job {self.source.desc} has no HTML, so it carries no base URL for its relative URLs."
                raise ValueError(msg)
            if not is_method_file_url(url=self.base_url):
                msg = f"A render job's base URL names a file of its method tree, under '{METHOD_FILE_URL_PREFIX}'."
                raise ValueError(msg)
        return self


class RenderedDocument(BaseModel):
    """What an engine returns: the file's bytes.

    The MIME type and the suffix are the format's (`DocGenFormat`), which the step's filename already ends
    in, so an engine does not restate them. A model rather than bare bytes, so the contract can grow an
    optional field without breaking an engine.
    """

    data: bytes


class LoadedResource(BaseModel):
    """What `RenderResources.load` returns: a file's bytes, and the media type its source gives it.

    `mime_type` is lowercased and without its parameters, such as `text/css`, and it is the source's word, never a
    guess, so it is `None` when the source gives none:

    - **`https://`**: the final response's `Content-Type`, after redirects; `None` when the response sends none.
    - **`data:`**: the type the URL declares.
    - **`pipelex-storage://`**: the type the storage provider has for the key. A cloud provider (S3, GCS) returns the
      content type recorded when the file was stored; the local and in-memory providers identify binary formats from
      the bytes and have none for a text format, such as a stylesheet or an SVG.
    - **A local path**, which only an unscoped run reads: `None`, since a file system records no type.
    - **A file of the method tree**, named by a URL under `METHOD_FILE_URL_PREFIX`: `None`, since a tree records none.

    A declared type is returned as declared, even a generic one such as `application/octet-stream`, and is not checked
    against the bytes. An engine that needs a type, such as an HTML engine that keeps a stylesheet only when it is
    `text/css`, falls back to its own guess from the URI or the bytes when the type is `None` or says nothing. A model
    rather than a tuple, so the contract can grow an optional field without breaking an engine.
    """

    data: bytes
    mime_type: str | None = None


class RenderResources(Protocol):
    """How an engine reads a file its document names, such as the image of an image block.

    Pipelex hands one to every render. It resolves `pipelex-storage://` keys through the run's storage
    provider, decodes `data:` URLs and fetches `https://` through the SSRF guard, and it refuses what the
    run's read scope does not allow, a local path included. A URL under `METHOD_FILE_URL_PREFIX`, which an
    engine joined to the job's `base_url` or to the URL of a stylesheet read that way, is a file of the
    document's method tree: it is resolved in the tree by the MTHDS standard's rules for a relative URL and
    read through the method file store, under the run's read scope, when it is an image, a stylesheet or a
    font. So is a relative reference of an HTML document an engine hands as written, against the job's
    `base_url`. Neither ever reaches a disk; a root-absolute local path is read as one, under the read scope. It is synchronous,
    since engines are, and it may be called from the thread the engine prints in.
    """

    def load(self, *, uri: str, position: str) -> LoadedResource:
        """Return the bytes a URI points at, with the media type its source gives them (`LoadedResource`).

        Args:
            uri: The URI the document names, or, for a relative URL, the URL an engine joined it to.
            position: Where the URI sits, in words, which a refusal names instead of the URI: "image 2 of the document".

        Raises:
            UriReadRefusedError: the run's read scope does not allow the URI.
            TemplateUrlRefusedError: the URI names no image, stylesheet or font of the document's method tree: it
                climbs above the tree's root, names a file the tree does not hold or one of another kind, or the
                document has no method tree to resolve it in.
            UriContentTooLargeError: the stored or local file or the data URL is past `[runtime.network] max_fetch_bytes`.
            RemoteFileTooLargeError: the URL serves a body past it.
            WorkRefusedError: the work policy refuses the files the print reads. An engine lets it through.
        """
        ...
