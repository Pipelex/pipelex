---
title: "Document Engine Plugins"
description: "How a PipeDocGen step finds the engine that prints it, a model of the doc_gen family, how a plugin declares its engines and their defaults, the render job an engine receives, what it shares with the built-in engine, the template checker it may offer, and how a runtime refuses at load what it cannot print."
---

# Document Engine Plugins

A [`PipeDocGen`](../building-methods/pipes/pipe-operators/PipeDocGen.md) step turns its inputs into a document file in two stages. The **compose stage** is Pipelex's own and is pure: it lays the inputs out, or renders the step's HTML template, or gathers the inputs as plain data for a template file, and it renders the file's name. The **print stage** hands the result to a **document engine**, which returns the file's bytes, and Pipelex stores them.

A document engine is a **model** of the `doc_gen` family, chosen the way a step chooses any model: by the step's `model`, or by the model deck's default. Its worker is contributed by a plugin, through the same `add_inference_backend` seam the inference backends use. Open Pipelex ships one engine, `reportlab-pdf`, which prints a `pdf` from the auto-layout of a step's inputs, and declares it in the kit's `internal.toml`. The Pipelex document generation plugin, `pipelex-doc-gen`, ships the engines for a `pdf` from an HTML template and for the office formats from outside this repository, and declares their models and their deck defaults itself when it loads.

---

## Sources, and the engines that print them

A step asks for a **format** (`pdf`, `xlsx`, `docx`, `pptx`), and its template decides the **source** the compose stage hands an engine:

| The step has | Source | What the engine receives |
| --- | --- | --- |
| No template (a `pdf`, `xlsx` or `docx`; a `pptx` needs a template file) | `layout` | The layout tree of the inputs |
| An HTML `template` or `.html` `template_file` (a `pdf` only) | `html` | The template rendered against the inputs |
| An office `template_file`, or a `template_input` naming the input whose file is the template | `template_file` | The file's bytes and the inputs as plain data |

Each engine is a model of the `internal` backend, declared with the sources it prints from as its `inputs` and its format as its `outputs`. The built-in engine is declared in the kit's `internal.toml`, which `pipelex update` refreshes, so an existing install receives it:

```toml
[reportlab-pdf]
model_type = "doc_gen"
sdk = "reportlab"
model_id = "print-pdf"
inputs = ["layout"]
outputs = ["pdf"]
costs = {}
```

| Engine | Prints | From | Declared by |
| --- | --- | --- | --- |
| `reportlab-pdf` | `pdf` | `layout` | Pipelex, in the kit's `internal.toml` |
| `pipelex-pdf` | `pdf` | `html`, `layout` | `pipelex-doc-gen`, when it loads |
| `pipelex-xlsx` | `xlsx` | `layout`, `template_file` | `pipelex-doc-gen`, when it loads |
| `pipelex-docx` | `docx` | `layout`, `template_file` | `pipelex-doc-gen`, when it loads |
| `pipelex-pptx` | `pptx` | `template_file` | `pipelex-doc-gen`, when it loads |

The model deck names the default engine for each format and source, keyed `<format>.<source>`, and a key naming a format and source no step can ask for fails when the deck loads. The kit's `5_doc_gen_deck.toml` sets the one default open Pipelex prints:

```toml
[doc_gen.choice_defaults]
"pdf.layout" = "@default-pdf"

[doc_gen.aliases]
default-pdf = "reportlab-pdf"
```

The plugin declares the defaults for the formats it prints, beneath the deck files: a deck file that sets the same format and source overrides it, and a user sets any default of their own in an `x_custom_*.toml` deck file, which overrides both. A step that names no engine prints on the deck's default, so it follows the install's deck, as an LLM step does. A step that names one, such as `model = "pipelex-pdf"` on a `pdf` without a template, prints on that engine wherever it runs.

---

## Registering an engine

A plugin registers a worker factory for its engine's sdk in the `doc_gen` family, declares the engine's model in the `internal` backend with `add_internal_model`, and declares the deck default for each format and source it prints with `add_doc_gen_default`:

```python
from pipelex.cogt.doc_gen.doc_gen_format import DocGenFormat, DocGenSource
from pipelex.plugins.contract import PLUGIN_API_VERSION
from pipelex.plugins.inference_backend_registry import InferenceFamily
from pipelex.plugins.registrar import PluginRegistrar


class MyDocGenPlugin:
    name = "my_doc_gen"
    targets_api = PLUGIN_API_VERSION

    def register(self, registrar: PluginRegistrar) -> None:
        registrar.add_inference_backend(family=InferenceFamily.DOC_GEN, sdk="openpyxl", make_worker=make_xlsx_worker)
        registrar.add_internal_model(
            name="pipelex-xlsx",
            spec={
                "model_type": "doc_gen",
                "sdk": "openpyxl",
                "model_id": "write-xlsx",
                "inputs": ["layout", "template_file"],
                "outputs": ["xlsx"],
                "costs": {},
            },
        )
        registrar.add_doc_gen_default(doc_gen_format=DocGenFormat.XLSX, source=DocGenSource.LAYOUT, model="pipelex-xlsx")
        registrar.add_doc_gen_default(doc_gen_format=DocGenFormat.XLSX, source=DocGenSource.TEMPLATE_FILE, model="pipelex-xlsx")
```

The model's `spec` is exactly the table a backend file would hold for it (`model_type`, `sdk`, `model_id`, `inputs`, `outputs`, `costs`, and any other model-spec field), and it is complete on its own: the `[defaults]` table of `internal.toml` is not applied to it. A default names a model, directly or through any reference the deck resolves.

`register` stores these declarations and validates nothing. The model manager merges them at boot, before it builds the deck, and refuses what it cannot merge with `PluginModelDeclarationError`, naming the plugin: a model whose name and model type the install's `internal.toml` already declares (the message names the file too), a table that is not a valid model spec, or a default for a format and source no step composes. A handle names one model per model type, so a plugin may declare another kind of a name the file declares. Model names are not global across backends, so a name another backend declares is left to the routing profile, as it is for a model a file declares. When the install disables the `internal` backend, or declares none, the plugin's models are not merged, as a disabled backend's own models are not loaded, and its defaults are left out with them, so a plugin never makes a boot fail that would succeed without it. A second plugin declaring the same model, the same name with the same model type, fails at registration with `DuplicateInternalModelError`, and the same format and source with `DuplicateDocGenDefaultError`, each naming both plugins. `pipelex plugins list` shows each declaration on the plugin's row.

A document engine is a kernel-layer capability, and so are its model and its defaults, so an out-of-tree engine publishes under the `pipelex.plugins.kernel` entry-point group (see [Inference Backend Plugins](inference-backend-plugins.md#shipping-it-as-an-out-of-tree-plugin) for the groups). `make_worker` is called for each print, with the model's spec, and imports the engine's library inside it, so `register` stays import-light and a process that never prints never imports the library. An engine loads its library, fonts and styles once per process, in the module that holds its worker, rather than per worker. A second registration of the same sdk fails loud at boot with `DuplicateInferenceBackendError`, naming both plugins.

---

## Refused at load, not at run

When a method loads, each `PipeDocGen` step resolves its engine: the model it names, or the deck's default for its format and source. The step is refused right there, before a run spends anything on inference, when:

- the deck names no engine for its format and source, and it names none (`DocGenEngineMissingError`, which names `pipelex-doc-gen` for every format and source but a `pdf` from the auto-layout, and says to run `pipelex update` for that one);
- the engine is `reportlab-pdf`, named by the step or through a default, and the install's `internal.toml` predates it (`DocGenEngineMissingError`, which says to run `pipelex update`);
- the engine it names is one of the plugin's, `pipelex-pdf`, `pipelex-xlsx`, `pipelex-docx` or `pipelex-pptx`, and the plugin is not installed (`DocGenEngineMissingError`, naming `pipelex-doc-gen`);
- the engine it names is any other model the deck does not define (an unknown model, located on the step's `model` field);
- the engine does not print its format from its source, by the `inputs` and `outputs` it declares (`DocGenModelCapabilityError`);
- the step has `table_fill = "append"` and the engine does not declare `table_append` among its `inputs` (`DocGenModelCapabilityError`, whose public code `model.capability_unsupported` names the engine and the capability), and likewise `table_update` for `update` and `sheet_range` for a step with a `sheet_range`;
- no installed plugin registers the engine's sdk (`DocGenEngineMissingError`, naming the engine and `pipelex-doc-gen`, or saying the built-in engine is disabled).

The other model families find a missing worker only when they build it, at run time; a document engine is checked when the method loads as well. A runtime therefore needs no rule of its own about what it prints: a host that must not print documents disables the built-in plugin with `runtime.plugins.disabled = ["reportlab"]` and installs no other engine, and every `PipeDocGen` step is refused at load.

---

## The contract: a render job in, bytes out

An engine's worker subclasses `DocGenWorkerAbstract` from `pipelex.cogt.doc_gen.doc_gen_worker_abstract`:

```python
def render(self, *, job: RenderJob, resources: RenderResources) -> RenderedDocument: ...
```

- **`RenderJob`** is plain data, which Pipelex builds in the print stage from the step's composition and hands to the worker in the same process. It has a JSON round trip for an engine that prints in another process, in which the template's bytes are URL-safe base64 and a date or a time is its ISO text. It holds the format and source, the file's name with its suffix, the document's title, and exactly the payload its source names, `layout` (a `LayoutDocument` from `layout_tree.py`), `html`, or `template` with `data`, the inputs as plain data by input name, and `table_fill`, described below. `template_name` names the template for messages: the path a method's template file has in its tree, or `the input 'workbook'` for a template a run input supplies, whose file the engine never sees by name. An HTML job whose template belongs to a method tree also carries `base_url`, described below. It carries no Pipelex object, so an ordinary Pipelex release does not break an engine; a change to it, or to the worker, is a change of the plugin contract.
- **`RenderResources.load(uri=…, position=…)`** is how an engine reads a file its document names, such as an image or a stylesheet. It resolves `pipelex-storage://` keys through the run's storage provider, decodes `data:` URLs, fetches `https://` through the SSRF guard, and refuses what the run's read scope does not allow, a local path included, with `UriReadRefusedError`. It reads a file of the document's method tree, named by a relative URL, as the next section describes. A stored, local, fetched or `data:` file past `[runtime.network] max_fetch_bytes` is refused with `input.too_large`; a file of a method tree is bounded by the limits its tree was loaded under instead. An engine reads nothing any other way. It returns a **`LoadedResource`**: the file's bytes as `data`, and as `mime_type` the media type the file's source gives it, described below.
- **`RenderedDocument`** holds the bytes. Their MIME type and suffix are the format's.

`render` is synchronous and runs on a thread of a print pool of its own, never on the event loop's default executor, which the engine's reads need, while `RenderResources.load` hands each read back to the event loop the print started from. The print stage that calls it ends the print with the event every inference call ends with, `Inference call ends`, carrying no tokens and no cost since an engine reports none (see [Summary events](../tools/logging.md#summary-events)), logged on the coroutine that awaits the thread, so a print cancelled from outside ends `cancelled`: at once when its engine has not begun, which it then never does, and otherwise once the thread has finished its render, which cannot be stopped; an engine overrides `render` alone and logs nothing for the print itself. An engine keeps no state from one print into the next. It signals a document it cannot print by raising `DocGenRenderError`, which passes through; anything else it raises, beyond a Pipelex error, is reported as a `DocGenRenderError` naming the engine and the file. The engine chooses the error's public code where it raises it, with `.with_error_code(...)`: `pipelex.docgen.content_unprintable` for the run's data it cannot lay out, an element taller than a page or an image that is not one, `pipelex.docgen.resource_refused` for a file the printed document may not name, `pipelex.docgen.template_invalid` for a template file it cannot read, and `runtime.unexpected`, the default, for its own failure. It declares those codes when it registers, as every plugin declares the codes its errors carry (see [Declaring the error codes a plugin raises](inference-backend-plugins.md#declaring-the-error-codes-a-plugin-raises)). A Pipelex error raised by `RenderResources.load`, such as `UriReadRefusedError` or `TemplateUrlRefusedError`, is let through as it came, so the caller reads why the file was refused.

The contract is what an engine uses in `pipelex.cogt.doc_gen`: the worker; the render job, its resources, the `LoadedResource` they return and the rendered document (`render_job.py`); the formats and sources (`doc_gen_format.py`); `DocGenRenderError`, the one error of `exceptions.py` an engine raises, `MarkdownFormattingBudgetError`, the one the contract raises to an engine that formats Markdown or converts it to HTML outside a template render, and `TemplateUrlRefusedError`, the one `RenderResources.load` raises for a relative URL naming no file of the method tree; the layout tree (`layout_tree.py`); the template check request and the findings a checker returns (`template_check.py`), with the input shapes the request carries (`InputShape` and `InputShapeKind` in `input_shape.py`); the range finder (`sheet_range.py`, described below); and the modules of the next section. The rest of the package is Pipelex's own side of the print. An engine reaches Pipelex only through the contract and the registration seam every plugin uses, which also hands a worker its model spec, its backend, its SDK clients and its reporting delegate: anything else in Pipelex may move or change in an ordinary release, while a breaking change to the contract moves `PLUGIN_API_VERSION`. A piece an engine is missing is added to the contract, rather than imported from elsewhere in Pipelex.

### Filling a template's Tables

A job of the `template_file` source carries `table_fill`, a `TableFill` from `pipelex.cogt.doc_gen.table_fill`, which says what the engine does with the records of a list input bound to a Table of the template: `replace`, the default, writes them over the Table's rows, `append` adds them after the rows the Table already holds, which is how a step records new rows in a workbook its caller supplies, and `update` writes each record into the one row it matches, which is how a step fills in the empty cells of a workbook's rows. A job of any other source always carries `replace`, and a job built with another fill is refused before it reaches an engine.

Only an `xlsx` step may ask for `append` or `update`, and an engine that can do one says so by declaring its capability among its model's `inputs`, beside the sources it prints from: `table_append` for `append`, `table_update` for `update`:

```python
spec = {
    "model_type": "doc_gen",
    "sdk": "openpyxl",
    "model_id": "write-xlsx",
    "inputs": ["layout", "template_file", "table_append"],
    "outputs": ["xlsx"],
    "costs": {},
}
```

A step that asks for `append` from an engine that does not declare it is refused when its method loads, so an engine written before the field never receives a job it would fill as a replacement. The field arrived with plugin API 11: an engine reads it, and its plugin targets the runtime's plugin API version, `PLUGIN_API_VERSION` in `pipelex/plugins/contract.py`, since a plugin targeting an earlier version is refused at boot.

#### Updating a Table's rows

Under `update`, the job also carries how a record finds its row and which of its cells may be written, all three set by Pipelex so an engine never decides a default, and absent under every other fill:

- `match_on`, a list of the records' fields whose columns are the Table's key, or `match_row`, the field holding each record's row position, exactly one of the two;
- `cells`, a `CellPolicy`: `fill_empty` or `overwrite`.

An engine that declares `table_update` honours these rules for every Table a list of records fills, and the `RenderJob` docstring states them for an engine's author:

- **Each record is written into the one row it matches**, and no row is added, removed or moved. With `match_on`, the key is the columns whose headers match those fields, compared as every header is (`pipelex.cogt.doc_gen.header_matching`), and a record matches the row whose key cells equal its key fields. With `match_row`, the field holds the row's position among the Table's data rows, one for the first, as the spreadsheet reader of `PipeStructure` counts it, so a method can read a Table, complete its records and write them back where they came from. The fields a record is matched by are not written.
- **Every record of a filled Table's list carries the matching fields.** A Table filled from a list whose records lack a `match_on` field, or the `match_row` field, fails the fill, and the engine's template checker reports it as an error, since only the engine knows which list fills which Table.
- **Nothing is written unless every record matches exactly one row.** The engine matches every record before it writes any cell, and fails the fill when a key appears twice in the Table, when a record matches no row, or when two records match the same row. A record whose `match_on` value is null, or whose `match_row` value is null, not a whole number, or outside 1 to the number of the Table's data rows, matches no row, and so fails the fill.
- **A null means "nothing produced"** and leaves its cell as it was, the opposite of the other fills, where a null empties what the template holds.
- **`fill_empty` writes only empty cells**, and a non-empty cell holding a different value is a conflict that fails the fill, while a cell already holding the value is left alone. **`overwrite` writes every cell a non-null field matches**, the step's explicit opt-in for corrections.
- **A formula cell, and every cell of a calculated column, is never written**, under either policy.
- **A failure names the Table, the column and the row's key or position**, and never a cell's value, which is the run's data.

The template check request carries the same fill and fields, so a checker can refuse what the update would, such as a `match_on` field no column of a filled Table matches or a field that matches a calculated column. When the method loads, Pipelex checks the other side, as far as it can without reading the template: the lists of records the step's data holds are an input that is a list of records and a list a structured input holds in a field, and at least one of them must carry every `match_on` field as a single value, or the `match_row` field as an integer or number field, since otherwise no Table could be updated. Another list that lacks them, or holds them with another kind, such as a list of notes or of attachments beside the list of line items, is not refused, since it may fill no Table: which list fills which Table is known only to the engine, so a Table filled from such a list is the checker's error and fails the fill.

The update joined the contract under plugin API 11 without a bump of its own: an engine written before it does not declare `table_update`, so it is never handed an update, and every job it does receive leaves the new fields unset.

#### Filling a range on a sheet

A step can fill a range of rows on a worksheet that holds no Excel Table, under `append` or `update`. Its job then carries `sheet_range`, a `SheetRangeFill` from `pipelex.cogt.doc_gen.sheet_range`: `list`, the path in `data` of the list of records that fills the range, its input's name first, and the range's `sheet` and `header_row`, each `None` when the step leaves it out. The list fills the range and no Table. `sheet_range` is `None` under `replace`, and a job, a composition or a check request built with one under `replace` is refused, since a replace on a range found by rules could clear the user's rows past a boundary no Table declares. An engine that fills ranges on sheets declares `sheet_range` among its model's `inputs`, and a step with a `sheet_range` is refused when its method loads otherwise. The template check request carries the same field.

The engine finds the range with Pipelex's range finder, which the spreadsheet reader of `PipeStructure` uses too, so the rows a read numbers 1 to n are the rows an update by `match_row` writes. Its public surface, in plain types, with openpyxl imported only when a function runs:

- `resolve_sheet_range(*, workbook, value_workbook, sheet_range, subject) -> SheetRegion` chooses the worksheet, reads the worksheet's one Excel Table as that Table, refuses one holding several, and otherwise finds the range by the rules below; `find_sheet_range(*, worksheet, value_worksheet, header_row, subject) -> SheetRegion` applies the rules to one worksheet;
- `resolve_named_range(*, workbook, name, subject) -> SheetRegion | None` reads a workbook-scoped or sheet-scoped name that refers to one range of at least two cells, `None` when the workbook defines no such user name, and refuses a name defined more than once or defined as anything but one rectangle of cells;
- `table_region(*, worksheet, table, subject) -> SheetRegion` reads an Excel Table as a region, and `choose_worksheet(*, workbook, sheet, subject)` chooses a worksheet by its name, ignoring case, or the only one;
- `SheetRegion` holds the region's `kind` (`RegionKind`: `table`, `named_range` or `sheet_range`), `name`, `sheet_title`, `header_row`, `first_column`, `last_column`, `last_row`, `totals_row_count`, `prefilled_row_count`, `uncached_prefilled_row_count` and `totals_placement`, with `data_rows`, `columns`, `totals_rows`, `prefilled_rows`, `last_sheet_row`, `nb_cells`, `label`, `short_label` and `row_label(sheet_row=…)` for messages; `cell_address` and `range_address` write an address as a formula does, `Expenses!C12` or `'March 2026'!C12`. `totals_row_count` counts the region's totals rows, which are not data rows, are not read and take no row position: a Table's totals row, or a sheet range's totals line followed by its footer rows. The totals line is the first row holding a cell that totals its column from the first data row, one aggregate such as `=SUM(C4:C5)` over two rows or more and nothing else, outside a cumulative column; the footer rows are the rows directly after it each holding, in the columns, a text label, no typed value but texts, and a formula referring to the totals line or a footer row above it, such as a VAT line or a grand total, a row holding a typed number, date or boolean, or no label, being a row of data instead; `totals_rows` lists them in order, the totals line first, and they keep together as one block. A sheet range's pre-filled rows are the rows of formulas holding no data directly after its last data row or its totals rows: a template's rows prepared for data to come, which an append writes into, keeping their formulas. `totals_placement` (`TotalsPlacement`) says where the totals rows sit: `after_data_rows`, right under the last data row, or `after_prefilled_rows`, under the pre-filled rows, when a row there totals its column from the first data row; `totals_rows` and `prefilled_rows` follow it, so an append writes into `prefilled_rows` and leaves `totals_rows` below them, and `last_sheet_row` is the last of them all. `nb_cells` counts the header row and the data rows only. `uncached_prefilled_row_count` counts the pre-filled rows holding a formula that stores no value at all, which a workbook saved without its calculated values leaves, and which may hold data: the reader does not read them and warns.
- `SheetRangeFields` holds the `sheet` and `header_row` fields every spelling of a sheet range shares, `SheetRange` and both operators' blueprints deriving from it.

The finder works on a workbook opened twice: with its formulas (`data_only=False`), which tell the totals line and a template's pre-filled rows, and with its stored values (`data_only=True`), which tell a formula holding data, one whose stored value is not empty, from one holding none, one storing an empty text or no value at all. Its rules are the MTHDS standard's ("Finding a Sheet Range"), and the [`PipeStructure` page](../building-methods/pipes/pipe-operators/PipeStructure.md#a-range-on-a-sheet) states them for an author. It reads only the cells the sheet stores, so a sheet whose formatting reaches its last row costs no more than the cells it holds. A range its rules cannot settle, and a Table with no header row or reaching outside the sheet's grid, raise `TableRangeUnclearError`, carrying the `sheet` and the `cell` by its address, and a worksheet or a name that cannot be chosen raises `TableSelectionError`, both from `pipelex.tools.tabular.exceptions` and both in `SHEET_RANGE_REFUSALS`. Their messages name cells by address and never quote a value. A checker may let them propagate: Pipelex turns either into an error finding carrying its message, so a run input's workbook is refused as `pipelex.docgen.template_input_unfit`, and a method's own template as `pipelex.docgen.template_invalid`.

The field joined the contract under plugin API 14 as an addition, an engine written before it never declaring `sheet_range` and so never being handed one. The version moved for the content generator's table read, whose `read_table` takes the step's whole selector, `table_selector`, in place of `table_name` (see [Content Generation Across Boundaries](distributed-content-generation.md)).

### Relative URLs: the files of the template's method tree

A relative URL in an HTML document, such as the `src` of the logo beside its template, a stylesheet's `href`, or a font a stylesheet names with `url()`, names a file of the template's method tree, by the MTHDS standard's rules for a file reference in a URL (the [Method Tree specification](https://mthds.ai/latest/spec/method-tree/), "File References"). An engine resolves it as HTML and CSS resolve one, by joining it to the URL of the file that holds it: `RenderJob.base_url` for the document's own URLs, and a stylesheet's URL for the URLs the stylesheet holds. The base URL stands for the template's place in its tree: `METHOD_FILE_URL_PREFIX` (`https://method-files.pipelex.invalid/`, a host in the `.invalid` domain, which never resolves), the tree's digest, then the template file's tree path, or the bundle's for an inline template. An engine hands a URL it joined under the prefix to `RenderResources.load`, like any other, and never fetches one itself: Pipelex resolves it in the tree's listing and reads the file through the method file store, under the run's read scope, never from a disk. A WeasyPrint engine passes `base_url` to `HTML(string=…, base_url=…)` and routes a URL under the prefix to `load` in its URL fetcher.

A URL that climbs above the tree's root, a root-relative one such as `/logo.png` once joined, a file the tree does not hold, a directory, and a file the tree's membership rule keeps out, such as a hidden or a gitignored one, are refused with `TemplateUrlRefusedError`, an input error naming the URL's position, what it resolved to and the template. So is a file of the tree that is not an image, a stylesheet or a font, told by its suffix, since a URL may come from a run's input and a printer embeds what a `rel="attachment"` link names. A job with no `base_url` has a template that belongs to no method tree, such as an inline template of a bundle loaded from a string with no file sent beside it: a relative URL of its HTML names no file, and `load` refuses it the same way. A URL under the prefix in a document with no HTML is refused too. An engine that never reads `base_url` keeps refusing a relative URL, as it did before the field existed. A URL with a scheme, such as `https://`, `data:` or `pipelex-storage://`, is read as it names, as before, and so is a root-absolute local path an engine hands as written, such as `/tmp/photo.png`, which only an unscoped run reads. A literal relative URL of a template is checked when the method loads, so a refusal at print comes from a URL built from the run's inputs.

### The media type of a file an engine reads

`LoadedResource.mime_type` is the type the file's source gives it, lowercased and without its parameters, such as `text/css`. Pipelex never guesses it, so it is `None` when the source gives none:

| Source | `mime_type` |
| --- | --- |
| `https://` | The final response's `Content-Type`, after redirects; `None` when the response sends none. |
| `data:` | The type the URL declares. |
| `pipelex-storage://` on S3 or GCS | The content type recorded when the file was stored. |
| `pipelex-storage://` on the local or in-memory provider | The type identified from the bytes, which covers binary formats only: a stylesheet or an SVG has none. |
| A local path, read only by an unscoped run | `None`: a file system records no type. |
| A file of the method tree, named by a relative URL | `None`: a method tree records no type. |

A declared type is returned as declared, even a generic one such as `application/octet-stream`, and is not checked against the bytes. An engine that needs a type keeps its own guess, from the URI's extension or from the bytes, for a file whose source gives none or gives one that says nothing. An HTML engine is the case in point, since a print library such as WeasyPrint keeps a linked stylesheet only when its type is `text/css`, and a stylesheet served from a URL with no extension, as a web font service serves one, can be typed only by what its server declared. The built-in PDF engine reads images only and never looks at the type, because Pillow identifies an image from its bytes.

---

## What an engine shares with the built-in one

A document should read the same whichever engine printed it, and a template should be held to the same rules whichever engine fills it, so an engine takes these from the contract rather than writing its own. None of them imports ReportLab, so an engine can use them without loading the built-in engine's library.

`pipelex.cogt.doc_gen.layout_display` holds the rules by which every engine shows a layout tree's values, the built-in engine included:

- **`display_scalar(value=…)`** writes a scalar as text: blank for nothing, `Yes` or `No` for a boolean, a whole float without its decimals, a date as `2026-09-29`, a datetime as `2026-09-29 14:05`, and a time of day as `09:07`, each followed by the UTC offset it states (` UTC`, ` +02:00`), if any.
- **`is_numeric_column(values=…)`** says whether a table's column holds numbers only, blanks aside, and at least one, a boolean not counting as a number: such a column is aligned right.
- **`markdown_as_html(markdown=…)`** converts a `MarkdownBlock` to an HTML fragment for an engine that writes HTML, with the one parser Pipelex reads Markdown with, as the `markdown` filter and the `Markdown` concept's HTML view do: CommonMark with tables and strikethrough, raw HTML shown as text, and a bare URL turned into a link only when it has a scheme, so a bare `README.md` stays text. An explicit link follows markdown-it's own rule, keeping any target but a `javascript:`, `vbscript:`, `file:` or non-image `data:` one, so `[x](README.md)` is a link, and an image becomes an `<img>`, where `format_markdown` below keeps only `http`, `https` and `mailto` links and prints an image's alt text. Inside a template render, the conversion is charged to the render's budget. Called from an engine's own code, outside any render, it spends from an allowance the print opens for the whole document, `[runtime.doc_gen_limits] max_markdown_characters`, which counts the HTML as well as the source, so the Markdown blocks of one document are bounded together; a conversion past it raises `MarkdownFormattingBudgetError`, as `input.too_large`, which an engine may let through as it is. The HTML an engine writes around the converted blocks is its own to bound.

`pipelex.cogt.doc_gen.formatted_markdown` holds what an engine prints a Markdown text from when it formats it in its own format, as a Word or an Excel template fill does, rather than through HTML. The structure and the conversion live in `pipelex/tools/markdown/markdown_formatting.py`, where the plain-data templates' `markdown` filter reads them too, and the contract module names them in its `__all__`, so an engine imports them from the contract and never from `pipelex.tools`, which may move in an ordinary release:

- **`format_markdown(markdown=…)`** reads a Markdown text with the one parser Pipelex reads Markdown with, by the rules the built-in PDF engine prints it by, which both take from `pipelex/tools/markdown/markdown_rules.py`: CommonMark with tables and strikethrough; raw HTML shown as text; a soft line break read as a space and a hard one, two trailing spaces or a backslash, as a line break; bullets alternating `•` and `–` by depth and an ordered list numbered from its own start; only an `http`, `https` or `mailto` target kept as a link, any other printing its text alone; an image never fetched, printed as `[image: alt]` in italics; a table cell aligned as its column's delimiter row sets; inline markup nested past fifty levels, which markdown-it does not cap, dropped and its text kept, as the built-in engine drops it, so a text cannot overflow the stack; and a node the converter does not know printed as its text rather than failing the document.
- **`FormattedMarkdown`**, what it returns, is plain data, as the layout tree is: its `blocks`, in order, each a `FormattedParagraph`, a `FormattedHeading` with its `level`, a `FormattedListItem` with its `marker` as printed, such as `•` or `3.`, and the paragraph or heading it opens with, its `heading_level` set for a heading, a `FormattedCodeBlock` with its `lines`, a `FormattedRule`, or a `FormattedTable` of rows of cells, each row marked `is_header` or not and each cell carrying its column's `alignment`, `left`, `center`, `right` or `None`; and in the blocks that print text, their `spans`, each a `TextSpan` with its `bold`, `italic`, `strikethrough` and `code` flags and the `link` it opens, if any, or a `LineBreakSpan`. Every block has a `list_depth` and a `quote_depth`, the list items and the quotations it sits in, 0 outside any: a quotation is its blocks one quote deeper, so `> # Title` is a heading at quote depth 1, and the rest of a list item, a later paragraph, a nested list, a code block or a table, follows it at the item's list depth. `str()` of it is its plain text, each block on lines of its own, indented under the list item it sits in with list markers kept, table cells separated by tabs, and every other piece of markup gone, for a place that cannot show formatting; and it is false when it holds no block, as for an empty or a blank text.
- **Its budget.** Inside a template render, as the `markdown` filter below converts, the conversion is charged to the render's budget the way the HTML conversion is, for every character of its source and every cell of its tables before it parses and for its result, bounded from the parsed tokens, before it builds it, a link's address counted with every span that carries it, since writing the structure out, as JSON or as its repr, writes the address once per span, and an overdraft is the render's own `RenderBudgetExceededError`, a Jinja `TemplateError`, which a template fill catches with every other error a tag raises. Called from an engine's own code, outside any render, it spends from a budget of its own, as large as one render's, and an overdraft raises `MarkdownFormattingBudgetError` (from `exceptions.py`), which the engine reports as its own fill error, naming where the value goes.

`pipelex.cogt.doc_gen.template_environment` holds **`make_plain_data_template_environment()`**, the Jinja environment an engine fills a template file's tags in when it fills them itself, as a Word template's tags are filled through docxtpl. It is synchronous; sandboxed as every Pipelex template is, each render spending from a budget of its own (see [Template Sandbox](template-sandbox.md)); strict, so a missing value fails the render instead of printing as empty text; and it registers Jinja's built-in filters and one of Pipelex's, `markdown`, since the plain data it reads holds no stuff for Pipelex's other filters to work on.

`{{ invoice.notes | markdown }}` reads a text as Markdown into a `FormattedMarkdown`, as the HTML templates' `markdown` filter reads it into HTML: None gives an empty one, any other value is read as its string form, and an undefined value fails the render, as it would anywhere in a strict template. An empty one is false, so a template leaves out a section whose notes are None, empty or blank by converting them once into a variable and testing it, `{% set notes = invoice.notes | markdown %}{% if notes %}…{{ notes }}…{% endif %}`: every conversion is charged to the render's budget, so testing `invoice.notes | markdown` and then printing `invoice.notes | markdown` converts the text twice and halves the length a render affords. How a `FormattedMarkdown` prints is the engine's business, so `make_plain_data_template_environment(finalize=…)` takes a function applied to every value a tag prints, before the environment converts it to text: an engine turns a `FormattedMarkdown` into its own form there and hands every other value back as it is. The environment wraps it to charge what is printed, which is why it is passed at construction rather than assigned afterwards. A filter block prints through it too, so `{% filter markdown %}…{% endfilter %}` formats the text of its body as `{{ … | markdown }}` formats a text. The block reads its body as printed text, though, so a None value printed in it reaches the filter as the text `None`: an optional value is converted with the tag form, which turns None into an empty one. Without one, a `FormattedMarkdown` prints its plain text, so a place that cannot format, such as a document's properties, prints clean text rather than asterisks.

---

## The template checker

An office template names the fields it is filled with in its own way, which Pipelex cannot read: an Excel workbook through its defined names and Tables, a Word document through its tags. So an engine that fills a template file overrides its worker's `check_template` (the request and findings are in `pipelex.cogt.doc_gen.template_check`):

```python
def check_template(self, *, request: TemplateCheckRequest) -> list[TemplateFinding]: ...
```

The request carries the template file's bytes and name, the shape of each input as an `InputShape` tree (which fields exist, which are lists, and what their items hold), the dry run's mock inputs as plain data, so the checker can also fill the template in memory, except under `update`, where the dry run sends no data, because mock records cannot match the template's real rows and the checker judges its structure alone, and the step's fill, `table_fill`, with `match_on`, `match_row` and `cells` under `update`, as the render job carries them. The template input of a step whose run supplies its template is not among the shapes, since it is the template rather than data. The dry run, and so `pipelex validate`, calls it for every step with an office template file: a finding of severity `error` fails the step with `PipeDocGenTemplateCheckError`, listing the findings, and a `warning` leaves the step valid and joins the verdict's advisory `warnings` as a `template_check_warning` item, its `message` and `location` becoming the item's message and its `template_location`. A dry run that returns no verdict logs it instead: `pipelex run --dry-run`, and a validation run for something other than a verdict, such as `pipelex fix bundle`'s or `pipelex build inputs`'. A template a run input supplies is unknown to the dry run, which reports a `template_check_warning` saying so and calls no checker. It is checked when a run supplies it instead: run setup, before any step starts, reads each such template a step certain to run takes from the run's inputs, and calls the checker with no `data`, and the print calls it again, with the run's data, before the engine fills the file. There an `error` finding refuses the run as the caller's, with `PipeDocGenTemplateInputUnfitError` and the public code `pipelex.docgen.template_input_unfit`, whose `input` and `finding` parameters name the input and what the checker found, and a `warning` is logged with the run. A checker that raises anything but a Pipelex error has failed on the template, which is refused for it: `pipelex.docgen.template_input_unfit` for a template a run input supplies, and `pipelex.docgen.template_invalid` with the reason `check_failed` for the method's own template file. The print checks a template a run input supplies with the worker it then fills it with. Write a finding's `message` and `location` for the template's author: the item is returned to whoever validates the method, through the CLI or the API. The default finds nothing. An HTML template, inline or in a `.html` template file, never reaches an engine's checker: Pipelex checks it itself, against the inputs' concepts, when the method loads. The built-in engine takes no template.

### What a template reads

The checker looks from the template towards the step's fields, so a template with no placeholder at all, such as a brand shell an organization binds to a [template role](../building-methods/pipes/pipe-operators/PipeDocGen.md#a-template-the-host-binds-to-a-role), finds nothing to refuse. Run setup therefore also asks the engine which of the step's input fields a template reads, and prints a bound template only when it reads at least what the step's own template does. An engine that fills template files overrides its worker's `read_template_fields` (the result and the comparison are in `pipelex.cogt.doc_gen.template_field_reads`):

```python
def read_template_fields(self, *, request: TemplateCheckRequest) -> TemplateFieldReads | None: ...
```

The request is the one the checker takes, with no `data`: the template's bytes and name, the shapes of the step's inputs and the step's fill. The answer is `TemplateFieldReads(paths=frozenset[str])`, every field path the template reads, or `None` when the engine cannot tell them all. The contract:

- **A field path names a value of the step's inputs by the names the inputs declare**, the keys of `request.inputs` and of each `InputShape`'s `fields`, never as the template spells them. It is an input's name, then each field it goes through, joined by dots, and an item of a list is written `[]` right after the list: `letter`, `invoice.number`, `invoice.customer.name`, `invoice.line_items[].amount`, and `invoices[].number` when the input is itself a list. Each name is a Python identifier, and `TemplateFieldReads` refuses a path of any other form.
- **Every format reports the same path for the same field.** A Word tag `{{ invoice.customer.name }}`, an Excel cell named `InvoiceCustomerName` and a PowerPoint text shape named `invoice_customer_name` all read `invoice.customer.name`. A loop variable is followed back to its list, so `{{ item.amount }}` in `{% for item in invoice.line_items %}` reads `invoice.line_items[].amount`, as a repeated slide's shape matched within the item does. An Excel Table, a named range, a PowerPoint table or chart, or a section that a list of records fills reads that list, `invoice.line_items`, and each of its columns bound to a field of the records reads that field of the items, `invoice.line_items[].amount`. A picture reads its image's path. Each name is matched as the fill matches it (`field_key` and `column_fields` in `pipelex.cogt.doc_gen.header_matching`), so the paths are those the fill would write.
- **A read is what the fill takes a value from**: a tag that prints or tests a field, and a name, a Table, a column or a shape the fill writes. A name matching no field, a column header matching no field and a variable the template binds itself are not reads.
- **A file is `IMAGE` or `DOCUMENT`.** An `Image` input is `InputShapeKind.IMAGE`, and every other file is `InputShapeKind.DOCUMENT`, an `Audio` recording included, since an engine prints both as a linked file; each lists its fields, its `url` among them.
- **A path stops at a value whose shape is not declared** (`InputShapeKind.ANY`), such as a JSON input: whatever the template reads under it, the path is that value's own, so `{{ data.total }}` on a JSON input `data` reads `data`. An input's shape describes at most `[interpreter.method_limits] max_shape_description_nodes` nodes, a class held by several fields counted under each, and a class reached once the next one would pass that is `ANY` too, so a class whose fields each hold several fields of the next one cannot make the shape multiply at every level.
- **Prefixes are optional.** A template that reads `invoice.line_items[].amount` reads `invoice.line_items` and `invoice` too, so an engine may report the paths a template reads whole, their leaves, or both: the comparison is the same.
- **All or nothing.** An engine that cannot tell every path a template reads, such as for a construct it does not follow, returns `None` rather than the part it knows. A partial answer could make a bound template that misses a field look complete, or hide a field the step's own template reads.
- **It raises only for a fault of its own.** A failure is logged and treated as `None`.

Run setup calls it on the bound template and on the step's own `template_file`, with the same worker, after the checker found no error in the bound template. The bound template covers the step when, for every path the step's own template reads, it reads that path or a path under it; for a `docx` or `xlsx` step without a `template_file`, which falls back to the auto-layout of all its inputs, it must read every input name. A bound template that misses a path is skipped as `uncovered`, naming the paths it misses, and either answer being `None` skips it as `coverage_unknown`. The default returns `None`, so an engine that does not override it never lets a bound template print: every step naming a role prints on its fallback.

---

## Where the print stage runs

The print stage is a content-generation leaf, like image generation or extraction: `ContentGenerator.make_rendered_document` hands a `RenderDocumentAssignment`, which carries the composition and the resolved engine, to `render_document_and_store`. The leaf authorizes the images the document names against the run's read scope, takes the dry-run branch, builds the engine's worker, prints and stores the file, and returns only the `DocumentContent` pointing at it, so the file's bytes never cross a workflow boundary. The dry run composes for real, which checks the templates against mock inputs, runs the template checker, and prints and stores nothing. See [Content Generation Across Boundaries](distributed-content-generation.md) for the leaves.

---

## Related

- [PipeDocGen](../building-methods/pipes/pipe-operators/PipeDocGen.md) — the operator, its formats, its templates and its `model`
- [Inference Backend Plugins](inference-backend-plugins.md) — plugin discovery, the entry-point groups and the `runtime.plugins.disabled` denylist
- [Storage Provider Plugins](storage-provider-plugins.md) — where the printed file is stored
- [Template Sandbox](template-sandbox.md) — what a composed template may read
