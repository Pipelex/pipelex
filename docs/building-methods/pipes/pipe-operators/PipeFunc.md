---
description: "Run custom Python functions inside Pipelex pipelines with PipeFunc. Add exact computation, business rules, and data transformations to your methods."
---

# PipeFunc

The `PipeFunc` operator provides an essential escape hatch, allowing you to execute arbitrary Python code from within a pipeline. It is for the work a model should not do: exact arithmetic, deterministic business rules, and reshaping data, for example with pandas or openpyxl.

!!! note "Keep other services out of a PipeFunc"
    A method receives its data through its inputs and hands its results to whatever runs it. Reading from a mailbox, a drive or a CRM, and writing back to one, belongs to that caller: an application using the SDK, an automation platform such as n8n, or an agent with its own connectors. A PipeFunc that calls another service works on your machine but fails on a sandbox-hosted deployment, where PipeFunc code runs in an isolated sandbox with no network access, no credentials and a short time limit. To read a web page or search the web, use [PipeExtract](PipeExtract.md) or [PipeSearch](PipeSearch.md).

## How it works

A `PipeFunc` step names a Python function of its method by the function's **import path from the root of the method's tree**: `function_name = "funcs.totals.compute_totals"` names the function `compute_totals` of the file `funcs/totals.py` in the method's folder. The [method tree](../../method-trees.md) is the set of files the method is made of, so the function travels with the method wherever the method goes.

1. **The load** locates the module in the tree and proves, from its source and without importing the module, that the function is a top-level `def` or `async def` of the module carrying the `@pipe_func()` marker. A function it cannot find or prove is a `pipe_func_function_refused` validation error on the step's `function_name`, saying what is missing.
2. **The step's first run, dry or real,** imports the module under its real name, with the tree's root first on Python's import path, so the module imports its siblings in the tree as it would anywhere else (`from funcs.rates import VAT_RATE`). The imported function is then checked against the calling convention and the step's output. Validating a method dry-runs its steps, so it imports the module too, and never calls the function.
3. **Each real run** calls the function with the current `working_memory`, and stores what it returns as the step's output.

Nothing is discovered or imported when Pipelex starts: a module's top-level code runs when a step that names one of its functions first runs, dry or real, or when the method loads if the module declares a [structure class](../../concepts/python-classes.md) or is imported by one that does. Read the Python of a method you did not write before you validate it: see [Methods You Did Not Write](../../../configuration/project-trust.md#methods-you-did-not-write).

## Writing a function

A function a `PipeFunc` step can call:

- **carries the `@pipe_func()` marker**, which takes no argument;
- **is a top-level function of its module**, a `def` or an `async def` the module defines itself: a function the module imports from elsewhere, or assigns to the name, is refused;
- **takes exactly one parameter**, named `working_memory` and typed `WorkingMemory`;
- **returns a `StuffContent` subclass**, such as `TextContent`, a `StructuredContent` model or `ListContent[SomeType]`, matching the step's `output`: a list type for an output such as `Text[]`, the concept's own structure class otherwise.

An `async def` function is awaited; a plain `def` function runs in a worker thread (via `asyncio.to_thread`), so it does not block the pipeline.

Here is a method holding its Python beside its bundle:

```text
invoicing/
├── METHODS.toml
├── invoicing.mthds
└── funcs/
    ├── rates.py
    └── totals.py
```

```python
# invoicing/funcs/totals.py

from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.stuffs.text_content import TextContent
from pipelex.system.registries.func_registry import pipe_func

from funcs.rates import VAT_RATE


@pipe_func()
async def concatenate_texts(working_memory: WorkingMemory) -> TextContent:
    """Retrieve two texts, concatenate them, and return a new text."""
    text1 = working_memory.get_stuff_as_str("text_a")
    text2 = working_memory.get_stuff_as_str("text_b")
    return TextContent(text=f"{text1} -- {text2} (VAT {VAT_RATE})")
```

```toml
# invoicing/invoicing.mthds

[pipe.combine_them]
type          = "PipeFunc"
description   = "Combine two text inputs using a custom Python function"
inputs        = { text_a = "Text", text_b = "Text" }
output        = "Text"
function_name = "funcs.totals.concatenate_texts"
```

A folder of modules, such as `funcs/` here, is a package with or without an `__init__.py`.

## Reading a list whose items may be missing

An input declared `Text[]` gives the function the items that exist: read it with `working_memory.get_stuff_as_list("readings", item_type=TextContent)`. An input declared `Text?[]` gives it every slot, a missing item's included, and `get_stuff_as_list_with_gaps` reads it. Each slot is then an item, or a `GapContent`: it is false in a test, its `reason` says why the item is missing, and its `record` is the whole absence record, with its `kind` and the problem of a failure.

```python
# survey/funcs/readings.py

from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.stuffs.gap_content import GapContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.system.registries.func_registry import pipe_func


@pipe_func()
def report_readings(working_memory: WorkingMemory) -> TextContent:
    """One line per reading, saying why each missing one is missing."""
    readings = working_memory.get_stuff_as_list_with_gaps("readings", item_type=TextContent)
    lines: list[str] = []
    for number, reading in enumerate(readings, start=1):
        if isinstance(reading, GapContent):
            lines.append(f"{number}. missing: {reading.reason}")
        else:
            lines.append(f"{number}. {reading.text}")
    return TextContent(text="\n".join(lines))
```

```toml
# survey/survey.mthds

[pipe.report_readings]
type          = "PipeFunc"
description   = "Report every reading, the missing ones included"
inputs        = { readings = "Text?[]" }
output        = "Text"
function_name = "funcs.readings.report_readings"
```

`get_stuff_as_list` refuses a list that holds a gap, so a function never takes one for an item by mistake. A function gives no gap itself: a `PipeFunc` declared `Text[]` returns the items it has. See [Lists whose items may be missing](../understanding-optionality.md#lists-whose-items-may-be-missing).

## Opening the file of an input

A `Document`, an `Image` or an `Audio` reaches your function as a reference: its `url` names the file and does not open it. To read the file, ask the working memory for a local copy with `working_memory.file_path(document)`, which returns a `pathlib.Path` you hand to any library that opens a file. This function adds up a column of an Excel workbook:

```python
# budgeting/funcs/budget.py

import openpyxl

from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.stuffs.text_content import TextContent
from pipelex.system.registries.func_registry import pipe_func


@pipe_func()
def total_budget(working_memory: WorkingMemory) -> TextContent:
    """Add up the amounts in the second column, below the header."""
    document = working_memory.get_stuff_as_document(name="budget")
    workbook = openpyxl.load_workbook(working_memory.file_path(document), data_only=True)
    amounts = [row[1].value for row in workbook.worksheets[0].iter_rows(min_row=2)]
    return TextContent(text=str(sum(amount for amount in amounts if amount is not None)))
```

```toml
# budgeting/budgeting.mthds

[pipe.total_budget]
type          = "PipeFunc"
description   = "Add up the amounts of the budget workbook"
inputs        = { budget = "Document" }
output        = "Text"
function_name = "funcs.budget.total_budget"
```

`openpyxl` is a package beyond the standard library, so the method declares it in its [`requirements.txt`](#declaring-the-packages-your-functions-need).

**Which files you can open.** Every file of the inputs the step declares in `inputs`, at any depth: each item of a `Document[]`, a document or an image held by a field of a structured concept, the images and the view of a `Page`. Pass the content as you read it from the memory, such as `working_memory.file_path(claim.photo)`. A file that only an undeclared input holds is refused with an error saying so, even though the function sees that input in its working memory: declare the input in the step's `inputs`. The sources of a `SearchResult` are web pages it cites rather than files, so they have no local copy.

**What the path names.** A temporary copy made for this one call, whose name is the file's own with any unsafe character removed. The extension is kept, and added from the file's type when the name has none or ends in something that is no extension, as `budget.v2` does, since some libraries, `openpyxl` among them, refuse a path whose extension they do not know. The copy is deleted when the function returns, so return what you read from it and never its path, as a document's `url` for instance: such an address fails the step. Returning the document you were given is fine: it keeps its own `url`. To return a changed copy of the file, write it as a [returned file](#returning-a-file). Changing the copy changes nothing of the original, and two steps running at once each have their own.

**When a file cannot be read.** Every file of the declared inputs is read before the function runs, whether or not the function opens it. A file that does not exist, a URL that does not answer, a file too large or a file the run may not read fails the step before any of your code runs, with an error naming the input, such as `claims[2].photo`. So a step that only passes a document along fails too when the document's file cannot be read.

### How large a file can be

- **Locally**, one file can hold up to `max_fetch_bytes` under `[runtime.network]`, 100 MB by default ([network configuration](../../../configuration/config-technical/network-config.md)), and the files of a call have no limit together.
- **On a deployment that runs functions in a sandbox**, the deployment sets both limits: the most one file may hold, and the most the files of one call may hold together.

A file past a limit fails the step with `input.too_large`, naming the input, the file's size and the limit. When the files of the call are past their limit together, the limit named is what the files read before this one left of it, so it says how small the file would have to be. A response a server sends compressed can also be refused on its compressed size: the error then says so, and gives the size and the limit in compressed bytes, that limit being 64 KiB above the one it comes from.

A workbook takes far more memory open than on disk. In its default mode, `openpyxl` holds every cell, and a densely filled workbook of 20 MiB needs about 800 MiB of memory, which a sandbox may not have. For a large workbook, open it in read-only mode, which reads the rows one after the other and needs little memory whatever the size:

```python
workbook = openpyxl.load_workbook(working_memory.file_path(document), read_only=True, data_only=True)
for row in workbook.worksheets[0].iter_rows(min_row=2, values_only=True):
    ...
workbook.close()
```

`pandas.read_excel` also stays well below the default mode. Read-only mode gives no links, though: its cells have no `hyperlink` attribute, so a function that reads the link behind a cell must use the default mode, and is the one memory limits. Reading every cell of a large workbook also takes time, whatever the mode, and a sandbox gives a function a short time limit.

## Returning a file

A function can build a file, such as a filled-in copy of a workbook it received, and return it as the step's output. Ask the working memory for a path with `working_memory.new_file_path(name="...")`, write the file there, and return a `Document` or an `Image` whose `url` is that path. This function appends a row to the user's workbook and returns the workbook:

```python
# budgeting/funcs/budget.py

import openpyxl

from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.system.registries.func_registry import pipe_func


@pipe_func()
def add_expense(working_memory: WorkingMemory) -> DocumentContent:
    """Append a row to the budget workbook, keeping all its formatting."""
    document = working_memory.get_stuff_as_document(name="budget")
    workbook = openpyxl.load_workbook(working_memory.file_path(document))
    workbook.worksheets[0].append(["Food", 120])
    path = working_memory.new_file_path(name="budget.xlsx")
    workbook.save(path)
    return DocumentContent(url=str(path))
```

```toml
# budgeting/budgeting.mthds

[pipe.add_expense]
type          = "PipeFunc"
description   = "Append an expense to the budget workbook"
inputs        = { budget = "Document" }
output        = "Document"
function_name = "funcs.budget.add_expense"
```

Once the function returns, the step checks the file and stores it with the run's other files, under the run's own storage, so deleting the run deletes it. The document the step outputs then carries the stored address, the type read from the file's bytes and the file's name, whatever the function wrote in them, and the next step and the caller open it as any other stored file. The user's own workbook is never changed. A file can be returned anywhere in the output: as the output itself, as an item of a list such as `Document[]`, or in a field of a structured concept.

**The name.** `new_file_path` takes a plain file name, never a path: a name holding `/` or `\` is refused, and characters a file system refuses become hyphens. Each call gives a new path, so two files of one name never meet. The extension must agree with what you write; a name without one, such as `"report"`, is given the one the file's bytes say. To have the stored file called something else, set the content's `filename`, again a plain name. The paths are deleted when the call ends.

**What a function may return.** A returned file is judged on its bytes, never on its name or on the `mime_type` the function sets, and it may be one of these ordinary document types:

- a PDF document, a Word document (`.docx`), an Excel workbook (`.xlsx`) or a PowerPoint presentation (`.pptx`);
- a CSV file (`.csv`) or a plain text file (`.txt`), in UTF-8;
- a PNG, JPEG, WebP or GIF image. An `Image` holds an image only, while a `Document` may hold any of these types.

Everything else is refused, executables, archives, HTML pages, XML documents and SVG drawings among them, and so is a file holding macros, whatever its extension: an `.xlsm`, a `.docm` or a `.pptm`, and an `.xlsx` holding a VBA project or an Excel 4.0 macro sheet alike. So is an Office file that could bring macros in another way: one embedding another file, an OLE object or an ActiveX control, and one attaching a template. A method narrows the list further with its output's [`file_formats`](../../concepts/file-formats.md): a step whose output takes only `xlsx` refuses a returned PDF.

**How large a returned file can be.** One file can hold up to `max_returned_file_bytes` under `[interpreter.pipe_func]`, 50 MiB by default, and the files one call returns up to `max_returned_files_bytes` together, 100 MiB by default.

**Which addresses a function may return.** Every document, image or audio the function returns, at any depth of its output, must carry one of three kinds of address:

- the unchanged address of a file of the inputs the step declares, with the public address it came with or none;
- a path `new_file_path` gave;
- a web address, `http` or `https`, which the function [chose or built](#returning-a-web-address).

Any other address fails the step, whether it is a storage address, a local path or a data URL the function made up, so a function never hands on a file it was not given.

A refused file or address fails the step as `pipe.output_invalid`, naming the field of the output at fault, such as `url` when the output is the file or `report.url` for a file in its `report` field. The caller is told the field only. The reason, such as the size and the limit, the type the bytes say, or the macros, is in the error's message, which a local run prints and which the operator's diagnostics of a hosted run keep.

## Returning a web address

A function can choose a document rather than build one: look up the page to read in a list, or build its address from a reference. Return a `Document`, an `Image` or an `Audio` whose `url` is that web address:

```python
# pricing/funcs/pages.py

from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.system.registries.func_registry import pipe_func

PRICE_PAGES = {
    "omega": "https://example.com/omega/prices",
    "tudor": "https://example.com/tudor/prices",
}


@pipe_func()
def choose_price_page(working_memory: WorkingMemory) -> DocumentContent:
    brand = working_memory.get_stuff_as_str(name="brand")
    return DocumentContent(url=PRICE_PAGES[brand.lower()])
```

```toml
# pricing/pricing.mthds

[pipe.choose_price_page]
type          = "PipeFunc"
description   = "Choose the page listing the prices of a brand"
inputs        = { brand = "Text" }
output        = "Document"
function_name = "funcs.pages.choose_price_page"
```

The address is a reference: this step does not fetch it, unless its output lists [`file_formats`](../../concepts/file-formats.md), which are checked on what the address serves. The next step, such as a [`PipeExtract`](PipeExtract.md), reads it as it reads a web address given as an input, so a page that does not answer fails that step. What the address serves is not held to the types and sizes of a file the function writes. Leave `public_url` unset: a web address is its own public address, and a different one fails the step. So does an address that is malformed or longer than 2,083 characters, the same limit as for a web address given as an input.

## The function name

`function_name` is a dotted import path: the module's path from the tree's root, its folders and its file name without `.py` joined by dots, then the function's name. A `function_name` holding no dot names no module, and is refused as the bundle is read, the message naming the migration command below.

Where the path starts depends on how the bundle reaches Pipelex:

- **A bundle of a method tree**, a method folder, a `.mthds` file in it, a library directory or a dependency package, imports from the root of its tree: the folder holding the method's `METHODS.toml`, or the folder handed over when there is none (see [Where a tree is rooted](../../method-trees.md#where-a-tree-is-rooted)).
- **A bundle passed as content**, with no file of its own, imports locally from Python's own import path, such as a module of your project or an installed package. On a sandbox-hosted deployment, it imports from the root of the Python submitted with it: the files of each library directory loaded beside it whose own tree holds no bundle, such as the directory a server writes a request's Python into. A library directory holding a bundle submits nothing, since its steps import from their own tree, and two directories submitting different files at one path refuse the load, since the sandbox writes them all under one root.

## One method's Python in a process

A local run imports a method's modules under their real names, with the tree's root first on the import path, so Pipelex keeps the methods of one process from stepping on each other:

- **No shadowing.** A top-level module of the tree named like a standard-library module, such as `json.py`, or like a module importable outside the tree, such as an installed package, is refused as the method is validated, the message naming the module, the file and what it would shadow. On a sandbox-hosted deployment, where a function runs in a sandbox holding its own packages, only a standard-library name is refused. The one exception is a `structures` module, which the runtime generates from a method's concepts (`pipelex build structures`), so the method's own copy of it is the intended one.
- **One tree's Python at a time.** A run holds the Python of the tree it imports from until its library is torn down, and every run of that same tree shares the hold. A step of another tree that would load its Python while it is held is refused, the message naming both trees by a bundle each holds and the start of its digest, never by a path on the machine: two trees could define modules of the same name, and one process has one module of each name. So a run whose own steps and a dependency package's steps both call Python is refused locally.
- **Eviction before the next tree.** Once no run holds a tree, its root leaves the import path, and the next tree to load its Python first removes every module imported from a file of the earlier tree, however it was imported, a helper your structure module imported while the method loaded included, so a process running several methods one after the other never runs one method's module for another's step. A module of a file the tree keeps out, such as one of a virtual environment inside the folder, is not the tree's and stays.

## The local import guard

While a run holds a tree, Pipelex serves the imports of every module under the tree's root:

- **A file the tree keeps out cannot be imported**, such as a `.gitignore`d module or a module of a virtual environment inside the folder: the import is refused with the membership rule that excluded it. What runs locally is what a sandbox would receive.
- **Every module runs from its source**: a `__pycache__` folder the method came with, which its tree digest and `methods.lock` do not cover, is never read, so what runs is the Python you can read. The modules of [structure classes](../../concepts/python-classes.md), and the ones they import from their own folder, are loaded the same way.
- **No bytecode is written into the tree**: no `__pycache__` folder appears beside your modules, so a method's files, and its tree digest, stay as they were written.

The guard covers imports only. A file your function reads with `open()` is not checked locally: read the files your method ships by their path in the tree, and keep in mind that a sandbox receives no other file of the method's folder.

## Sandbox-hosted execution

On a sandbox-hosted deployment, the runner never imports a method's Python. Validation proves each function's form from the method's files, and each call of a `PipeFunc` step runs in a sandbox that receives every file of the step's tree except its `.mthds` files, written at their paths in the tree, the tree's root first on the import path. The run carries none of those files: it names the step's tree by its digest, and whoever runs the call reads the files through the deployment's method file store. A run handed to a worker goes on after the folder the runner read the method from is gone, because the orchestrator that hands it over first copies the trees of the run's steps into the store the worker reads. A structure class is refused wherever the load finds one, in the library directory's own tree or in a package or repository nested in it. The sandbox generates the `structures` module from the method's concepts, so a function can `from structures import <domain>__<Concept>` without the method shipping a copy.

A sandbox has no network access and reaches no storage, so the deployment hands it the data of the call: the run's working memory, the stored texts in it included, and, when the deployment's sandbox plugin hands files over, [the files of the inputs the step declares](#opening-the-file-of-an-input). The deployment reads those files itself, under the run's own read permissions, before it starts the sandbox, and hands over no other file of the run: a document of an undeclared input stays a reference. `working_memory.file_path(document)` is then called as it is locally. On a deployment whose sandbox plugin does not hand files over, it refuses every file, with an error saying that the working memory was handed none.

A file a function writes with [`new_file_path`](#returning-a-file) is brought back from the sandbox by the deployment, when its sandbox plugin does so, and checked and stored there under the same rules as locally; on a deployment whose plugin does not, a step whose function returns a file fails, saying that the deployment brings no returned file back. Every address the function returns is checked on the deployment's side too, against the files of the step's declared inputs as the deployment sent them.

The Daytona sandbox receives no storage credential and reaches no network. A document or an image in the working memory may carry a `public_url`, possibly a temporary signed link, which your function can read and return but cannot fetch there.

## Migrating flat function names

A `PipeFunc` step used to name its function by a flat name, the key under which a process-wide function registry held every `@pipe_func` function of every scanned directory, and `@pipe_func(name="...")` gave a function another key. The registry is retired: a flat name is refused, and `@pipe_func()` takes no argument. One command rewrites a method:

```bash
pipelex fix function-names invoicing/
pipelex fix function-names invoicing/ --dry-run
```

For each `PipeFunc` step whose `function_name` holds no dot, it finds the marked function of the tree that the flat name registered and writes its import path, then drops the argument of every `@pipe_func(name=...)` marker. It imports nothing and keeps every comment and alignment of your files. A flat name that no module of the tree registers, or that two register, is left as it is and reported with the markers registering it, a marker whose name is not a string literal is reported too, and the command exits `1`. See [Fix Commands](../../../tools/cli/fix.md#fix-function-names).

## Declaring the packages your functions need

When your functions import a package beyond Pipelex and the standard library, such as pandas or openpyxl, declare it in a `requirements.txt` at the root of the method's folder, one PEP 508 requirement per line. Pipelex checks it when the method loads and refuses the method, naming each requirement that is not met, rather than letting the function fail at its first import. Locally the check reads the interpreter Pipelex runs in and the refusal gives the `uv pip install` command that fixes it; on a sandbox-hosted deployment it reads the packages the sandbox holds, which are all a PipeFunc gets there. Pipelex never installs anything. The rules of the file are in [Method Trees](../../method-trees.md#python-packages-requirementstxt).

## Configuration

### MTHDS Parameters

| Parameter       | Type   | Description                                                                                                      | Required |
| --------------- | ------ | ---------------------------------------------------------------------------------------------------------------- | -------- |
| `type`          | string | The type of the pipe: `PipeFunc`                                                                                 | Yes      |
| `description`   | string | A description of the function operation.                                                                         | Yes      |
| `function_name` | string | The function's import path from the root of the method tree, such as `"funcs.totals.compute_totals"`.          | Yes      |
| `output`        | string | The concept to associate with the function's return value.                                                       | Yes      |
| `inputs`        | table  | The inputs the step reads, by name. Their files are the ones the function can open with `working_memory.file_path(...)`. | No       |

## Related Documentation

- [Method Trees](../../method-trees.md) - The files a method is made of, and where its tree is rooted
- [Advanced Customizations](../../../advanced/index.md) - Extend Pipelex with custom logic
- [Working Memory](../working-memory.md) - How pipes access and share data
