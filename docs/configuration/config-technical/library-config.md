---
title: "Library Directories and Bundle Loading"
description: "Tell Pipelex where to find your `.mthds` bundle files. Point to a bundle directly or configure library directories for automatic discovery."
---

# Library Directories and Bundle Loading

When running pipelines, Pipelex needs to find your `.mthds` bundle files. There are two approaches:

1. **Point to the bundle file directly** - The simplest option. Just pass the path to your `.mthds` file. No configuration needed.

2. **Configure library directories** - For larger projects. Pipelex scans directories to discover all bundles, letting you reference pipes by code.

Most users should start with the first approach.

## The Simplest Way: Use the Bundle Path Directly

If you just want to run a pipe from a single `.mthds` file, **you don't need any library configuration**. Simply point to your bundle file:

```bash
# CLI: run the bundle's main_pipe
pipelex run bundle path/to/my_bundle.mthds

# CLI: run a specific pipe from the bundle
pipelex run bundle path/to/my_bundle.mthds --pipe my_pipe
```

```python
from pipelex.pipeline.runner import PipelexMTHDSProtocol

# Python: run the bundle's main_pipe
runner = PipelexMTHDSProtocol(
    bundle_uris=["path/to/my_bundle.mthds"],
)
response = await runner.execute(
    inputs={...},
)
pipe_output = response.pipe_output

# Python: run a specific pipe from the bundle
runner = PipelexMTHDSProtocol(
    bundle_uris=["path/to/my_bundle.mthds"],
)
response = await runner.execute(
    pipe_code="my_pipe",
    inputs={...},
)
pipe_output = response.pipe_output
```

This is the recommended approach for newcomers and simple projects. Pipelex reads the file directly - no discovery needed.

!!! tip "When to use library directories"
    The library directory configuration below is useful when you have **multiple bundles across different directories** and want to reference pipes by code without specifying the bundle path each time. For most use cases, pointing to the `.mthds` file directly is simpler.

---

## How Pipeline Discovery Works

When you initialize Pipelex with `Pipelex.make()`, the system:

1. **Lists the method trees of your library directories** and loads the `.mthds` files they hold
2. **Discovers Python structure classes** that inherit from `StructuredContent`
3. **Loads pipeline definitions** including domains, concepts, and pipes
4. **Registers custom functions** decorated with `@pipe_func()`

All of this happens automatically - no configuration needed.

## Configuring Library Directories

When executing pipelines, Pipelex needs to know where to find your `.mthds` files and Python structure classes. You can configure this using a **3-tier priority system** that gives you flexibility from global defaults to per-execution overrides.

### The 3-Tier Priority System

Pipelex resolves library directories using this priority order (highest to lowest):

| Priority | Source | When to Use |
|----------|--------|-------------|
| **1 (Highest)** | Per-call `library_dirs` parameter | Override for specific pipeline executions |
| **2** | Instance default via `Pipelex.make(library_dirs=...)` | Application-wide default |
| **3 (Fallback)** | `PIPELEXPATH` environment variable | System-wide or shell session default |

!!! info "Empty List is Valid"
    Passing an empty list `[]` to `library_dirs` is a valid explicit value that **disables** directory-based library loading. This is useful when using `mthds_contents` directly without needing files from the filesystem.

### Using the PIPELEXPATH Environment Variable

The `PIPELEXPATH` environment variable provides a system-wide default for library directories. It uses PATH-style syntax:

- **Unix/macOS**: Colon-separated paths (`:`)
- **Windows**: Semicolon-separated paths (`;`)

**Bash / Zsh (macOS/Linux):**

```bash
# Single directory
export PIPELEXPATH="/path/to/my/pipelines"

# Multiple directories (colon-separated)
export PIPELEXPATH="/path/to/shared_pipes:/path/to/project_pipes"

# Add to your ~/.bashrc or ~/.zshrc for persistence
echo 'export PIPELEXPATH="/path/to/my/pipelines"' >> ~/.bashrc
```

**PowerShell (Windows):**

```powershell
# Single directory
$env:PIPELEXPATH = "C:\path\to\my\pipelines"

# Multiple directories (semicolon-separated)
$env:PIPELEXPATH = "C:\shared_pipes;C:\project_pipes"
```

**In a `.env` file:**

```bash
# .env file in your project root, a folder you trust (pipelex trust .)
PIPELEXPATH=/path/to/shared_pipes:/path/to/project_pipes
```

### Using the CLI `--library-dir` Option

When running pipelines from the command line, use the `-L` or `--library-dir` option. This option can be specified multiple times to include multiple directories.

```bash
# Single directory
pipelex run pipe my_pipe -L /path/to/pipelines

# Multiple directories
pipelex run pipe my_pipe -L /path/to/shared_pipes -L /path/to/project_pipes

# Combined with other options
pipelex run bundle my_bundle.mthds --inputs data.json -L /path/to/pipelines

# Available on multiple commands
pipelex validate --all -L /path/to/pipelines/dir
pipelex show pipe --all -L /path/to/pipelines/dir
pipelex which my_pipe -L /path/to/pipelines/dir
```

!!! tip "CLI Option Overrides PIPELEXPATH"
    When you use `-L` on the command line, it takes precedence over any `PIPELEXPATH` environment variable that may be set.

### Setting Instance Defaults with `Pipelex.make()`

For Python applications, you can set a default library directory when initializing Pipelex. This default will be used for all subsequent `PipelexMTHDSProtocol.execute()` calls unless overridden.

```python
from pipelex.pipelex import Pipelex
from pipelex.pipeline.runner import PipelexMTHDSProtocol

# Set instance-level defaults at initialization
Pipelex.make(library_dirs=["/path/to/shared_pipes", "/path/to/project_pipes"])

# All PipelexMTHDSProtocol.execute() calls will use these directories by default
runner = PipelexMTHDSProtocol()
response = await runner.execute(
    pipe_code="my_pipe",
    inputs={"input": "value"},
)
pipe_output = response.pipe_output
```

### Per-Runner Override with `PipelexMTHDSProtocol`

For maximum flexibility, you can override library directories on each `PipelexMTHDSProtocol` instance:

```python
from pipelex.pipelex import Pipelex
from pipelex.pipeline.runner import PipelexMTHDSProtocol

# Initialize with default directories
Pipelex.make(library_dirs=["/path/to/default_pipes"])

# Use the default directories
runner1 = PipelexMTHDSProtocol()
response1 = await runner1.execute(
    pipe_code="default_pipe",
    inputs={"input": "value"},
)
pipe_output1 = response1.pipe_output

# Override for a specific execution
runner2 = PipelexMTHDSProtocol(
    library_dirs=["/path/to/special_pipes"],  # Overrides instance default
)
response2 = await runner2.execute(
    pipe_code="special_pipe",
    inputs={"input": "value"},
)
pipe_output2 = response2.pipe_output

# Disable directory loading (use only mthds_contents)
runner3 = PipelexMTHDSProtocol(
    library_dirs=[],  # Empty list disables directory-based loading
)
response3 = await runner3.execute(
    mthds_contents=[my_mthds_string],
    inputs={"input": "value"},
)
pipe_output3 = response3.pipe_output
```

### Priority Resolution Examples

**Example 1: Environment variable as fallback**

```bash
# Shell: Set PIPELEXPATH
export PIPELEXPATH="/shared/pipes"
```

```python
from pipelex.pipeline.runner import PipelexMTHDSProtocol

# Python: No library_dirs specified anywhere
Pipelex.make()  # No library_dirs

# Uses PIPELEXPATH: /shared/pipes
runner = PipelexMTHDSProtocol()
response = await runner.execute(pipe_code="my_pipe", inputs={...})
pipe_output = response.pipe_output
```

**Example 2: Instance default overrides PIPELEXPATH**

```bash
# Shell: PIPELEXPATH is set
export PIPELEXPATH="/shared/pipes"
```

```python
from pipelex.pipeline.runner import PipelexMTHDSProtocol

# Python: Instance default set
Pipelex.make(library_dirs=["/project/pipes"])

# Uses instance default: /project/pipes (PIPELEXPATH ignored)
runner = PipelexMTHDSProtocol()
response = await runner.execute(pipe_code="my_pipe", inputs={...})
pipe_output = response.pipe_output
```

**Example 3: Per-call override takes highest priority**

```python
from pipelex.pipeline.runner import PipelexMTHDSProtocol

Pipelex.make(library_dirs=["/default/pipes"])

# Uses per-runner value: /special/pipes
runner = PipelexMTHDSProtocol(
    library_dirs=["/special/pipes"],  # Highest priority
)
response = await runner.execute(
    pipe_code="my_pipe",
    inputs={...},
)
pipe_output = response.pipe_output
```

### Best Practices

1. **Use PIPELEXPATH for shared libraries**: Set it in your shell profile for directories that should always be available.

2. **Use `Pipelex.make(library_dirs=...)` for application defaults**: When building an application, set sensible defaults at initialization.

3. **Use per-call `library_dirs` for exceptions**: Override only when a specific execution needs different directories.

4. **Use empty list `[]` for isolated execution**: When you want to execute only from `mthds_contents` without loading any file-based definitions.

5. **Include structure class directories**: Remember that `library_dirs` must contain both `.mthds` files AND Python files defining `StructuredContent` classes.

## Which Files Are Loaded

A library directory's `.mthds` files are the bundles of its [method trees](../../building-methods/method-trees.md): the directory's own tree, and the tree of each nested package (a folder holding its own `METHODS.toml`) and nested repository (a folder holding `.git`) under it, each loaded as a method of its own whose steps read only its own files. A file the membership rule keeps out is never loaded:

- a hidden file or folder, such as `.venv/`, `.git/` or `.pytest_cache/`;
- a `__pycache__/` or `node_modules/` folder, or a folder holding a Python virtual environment, such as `venv/`;
- a file a `.gitignore` of the tree ignores, such as a run's output folder, which holds a `.gitignore` ignoring everything in it.

A library directory whose own tree is empty, one holding nothing but nested packages or repositories, loads the methods nested in it all the same. A nested package or repository that holds no `.mthds` file is skipped before its tree is listed, so a checkout with nothing to load, such as a submodule holding a symbolic link, never refuses the load; one that holds a bundle follows every rule below. A symbolic link inside a library directory's tree refuses the load, naming the link. A directory with more files than `[interpreter.method_tree_limits]` allows is refused before any file is read, and so is one whose `.gitignore` files and `exclude` patterns take more than its `max_match_steps` to match, with the advice to point at the method's own folder or to raise the limits. Looking for the methods nested in a directory whose own tree is empty is held to `max_match_steps` too. The limits are read once per load. When a server loads its own library directories beside the bundles a caller submits, a tree of those directories that cannot be listed is a `HostLibraryTreeError`, a fault of the server's configuration whose message, naming its paths, never reaches the caller; a dependency package's tree that cannot be listed is refused naming the package by its address, never by the directory it was installed into.

The structure classes and `@pipe_func()` functions of a library directory are discovered by scanning its Python files, which skips the directories listed in the `excluded_dirs` array under `[interpreter.scan]` in `pipelex.toml` (virtual environments, `.git`, caches, `node_modules`, `results` and the like); a value that is not an array, such as a single string, fails the boot. That list no longer decides which `.mthds` files load.

Before any of that Python is imported, each tree of the load that holds Python and a `requirements.txt` at its root has its requirements checked against the interpreter Pipelex runs in, and a method whose requirements are not met, or whose file holds a line the MTHDS standard refuses, such as `-r base.txt` or `-e .`, refuses the load (see [Method Trees](../../building-methods/method-trees.md#python-packages-requirementstxt)). When a server loads its own library directories beside a caller's bundles, such a refusal is a `HostLibraryRequirementsError`, a fault of the server's configuration whose message, naming its paths, never reaches the caller, as a tree it cannot list is a `HostLibraryTreeError`. A project root handed over as a library directory is such a tree, so its own `requirements.txt` is read as its methods' declaration: hand over the folder holding your methods rather than the project root, or keep the root's file to plain PEP 508 requirements that the interpreter meets.

A method of a server's own library directories that refuses to load for any other reason, such as a pipe that does not validate, a template that does not parse or a model the deck does not define, is the deployment's fault too, never the caller's. Loaded beside a caller's bundles, its refusal becomes a `HostLibraryLoadRefusalError`, carrying `pipelex.config.invalid`, which an API answers with a `500` whose message only the operator view of the problem carries, rather than an invalid verdict on the caller's bundles. The same refusal in the bundles the caller submits stays the caller's verdict, a `422`, and so does a refusal in library directories a local run declares the caller's own (`library_dirs_are_callers`), as the CLI's `-L` directories are.

A process that loads the same transported method again and again, such as a hosted worker running every branch of a batch, builds the method's concept classes once: `load_from_crate` keeps them per crate and hands the same classes to every later load of it. The `max_classes` key under `[interpreter.crate_class_cache]` in `pipelex.toml` bounds the classes kept over all methods, a class of many fields counting as several, the least recently used method leaving first, and `0` turns the cache off. Loading library directories never uses it. [Runtime Bridge & Transport](../../under-the-hood/runtime-bridge-and-transport.md) says when a load may reuse the classes.

## How Many Items a Method May Declare

A method can declare a fixed number of items for one slot in three ways: an input or an output written `Concept[N]`, and a controller step's `nb_output = N`, which reaches a `PipeLLM` step as the number of objects it generates and a `PipeImgGen` step as the number of images. A run can ask for one too, with its `output_multiplicity`. A dry run, the one every validation runs, builds one mock item for each declared item, so a few characters of a method could otherwise make a validation build millions of objects.

Every load therefore holds each declared count to a maximum, and every dry run to a budget, set under `[interpreter.method_limits]` beside the bounds on a method's shape described below:

```toml
[interpreter.method_limits]
max_declared_item_count = 1000
max_declared_item_count_ceiling = 1000
max_dry_run_mock_items = 100000
max_nested_image_paths = 1000
max_dry_run_mock_text_characters = 20000000
max_expected_shape_fields = 1000
max_file_input_walk_visits = 10000
max_needed_inputs_walk_steps = 200000
max_shape_description_nodes = 100000
```

A load for a validation or a run reads every count the method declares, in its own bundles and in the dependency packages it loads, before it builds anything, and refuses a method declaring more items for one slot than the maximum with [`pipelex.deployment.declared_count_over_limit`](../../errors/pipelex/deployment/declared_count_over_limit.md), naming the slot, the count and the maximum. A validation answers it as its invalid verdict, and a run refuses to start. A run whose own `output_multiplicity` passes the maximum is refused the same way before it starts. The dry run's mock builders hold the same maximum, so a path that skipped the load's check cannot build more mock items either: for a fixed count they refuse rather than build fewer, since a fixed slot's value must have its declared length. A variable list, `Concept[]`, declares no count: the dry run builds it at its own default length, `inference.dry_run.nb_list_items`, shortened to the maximum when the maximum is lower, so a method declaring no count is never refused by it.

The maximum is this runtime's, not a rule of the MTHDS language: a method declaring 5,000 items is valid MTHDS that this runtime, at its default, refuses to load. To accept larger counts, raise `max_declared_item_count` in your project's `.pipelex/pipelex.toml`, and `max_declared_item_count_ceiling` with it: the configuration refuses a maximum above its own ceiling.

A host serving several callers may raise the maximum per request: the Pipelex API takes a [`max_declared_item_count`](../../api-server/pipe-run.md#declared-item-count-max_declared_item_count) on its run, validation and method routes, and a run carries it to every process that runs a part of it, so a worker holds the run to the request's maximum rather than its own configuration. A request's maximum only raises the deployment's: the larger of the two is in force, so a maximum below the deployment's is accepted and changes nothing, and a method of the host's own library directories, its installed methods or `PIPELEXPATH`, loading beside the caller's, is never refused for what the caller states. That field arrives in a request's JSON body, so a caller could raise its own limit: a request's maximum may be at most `max_declared_item_count_ceiling`, and one above it is a `422` `request.invalid` naming the field. By default the ceiling equals the deployment's maximum, so no request can raise it. A deployment that sits behind a trusted front setting each request's maximum itself, as the hosted plane does from the caller's plan, raises `max_declared_item_count_ceiling` to the highest maximum that front sends, and that front strips the field from what its own callers send.

The maximum bounds one slot at a time, which leaves their sum and their products open: twenty inputs each declaring the maximum, or a batch over a list whose every branch builds another list, make one dry run build far more than any slot declares. So every item a dry run builds, a mock input, a mock output or a text a dry `PipeCompose` renders, whatever the slot, counts against one budget, `max_dry_run_mock_items`, shared by the concurrent branches of a batch. The budget covers one in-process validation, the hosted validation sweep included since it runs in one activity, and one in-process dry run, its mock inputs and its pipes together. A dry run that would pass it is refused with [`pipelex.deployment.dry_run_mock_budget_exceeded`](../../errors/pipelex/deployment/dry_run_mock_budget_exceeded.md), naming the budget. A request cannot change the budget. A distributed dry run, whose pipes run in worker activities, counts each activity against a budget of its own, so there the bound holds per activity, not per run.

A template that reads a structure is analyzed, when its pipe is built, for the images the structure holds, so that a `| with_images` reference sends them to the model beside the prompt. Each place a nested structure is held counts its image fields again, so a structure whose every level holds the level below twice holds a number of image fields that doubles with each level. A pipe whose template reads a structure holding more image fields than `max_nested_image_paths` is refused when its method loads with [`pipelex.deployment.image_paths_over_limit`](../../errors/pipelex/deployment/image_paths_over_limit.md), naming the structure and the limit; holding the images in a list counts that list once. A request cannot change it.
A mock object counts as many items as it holds objects: itself, and every object of a concept nested in its fields, at any depth, optional fields and the items of a list field included, so a structure whose concepts nest several others counts every object it makes a dry run build. An object with more than 20 fields counts one item for every 20 of them, the last ones rounded up, so an object of 50 fields counts as three. A mock text counts once whatever its length, so its length is held to a second budget, `max_dry_run_mock_text_characters`: every mock text a dry run fills to a field's constraints, such as a `min_length`, a `pattern` or a `format`, adds its length to it, and a dry run that would pass it is refused with [`pipelex.deployment.dry_run_mock_text_budget_exceeded`](../../errors/pipelex/deployment/dry_run_mock_text_budget_exceeded.md). Drawing a text from a `pattern` takes steps, one for each part of the pattern the draw goes through and each character the pattern is written with, and the steps of all the draws are held to the same number, on a count of their own. Once the draws of a field have taken some tens of thousands of steps, a thousand texts or so of an ordinary pattern, the dry run reuses a text it already has for that field, and a field with `examples` that satisfy it is never drawn for. Both budgets share the same scope, and neither can be changed by a request. A dry run builds its mock inputs and every mock object or record its pipes make, structured searches, spreadsheet reads and function pipes included, in a small pool of worker threads, off the event loop, so a structure that takes long to mock never holds up the other requests a server is answering.

More bounds cover work whose size a method's shape, rather than its counts, decides. Pipelex writes examples of a concept's shape in three places: the example a refused input's message quotes, the inputs template `pipelex build inputs` and `pipelex-agent inputs` write, and an output's JSON or Python rendering by `pipelex build output`. A concept whose fields each hold several fields of the next concept describes an example that multiplies at every level, so past `max_expected_shape_fields` fields, a nested concept in any of these examples is named, as `ClassName(...)`, rather than written out; the JSON Schema rendering refers to each concept once and needs no bound. To find the steps that will read a run's files, Pipelex walks the method from its entry pipe, visiting a pipe reached again with the same inputs once; a method whose walk would visit more than `max_file_input_walk_visits` pipes, a thousand of the steps and inputs the visits go through counting as one more, is refused with [`pipelex.deployment.file_input_walk_budget_exceeded`](../../errors/pipelex/deployment/file_input_walk_budget_exceeded.md), naming the budget. The walk depends on the method alone, never on the input values, so a validation makes it from each pipe it dry-runs whose mock inputs hold a file or that takes an `Anything` or `Dynamic` input, either of which a run may fill with a file, and reports a method past the budget as its invalid verdict rather than leaving it to the first run with files; a run with file inputs makes it before any of them is stored, so a refused run leaves nothing behind. Neither default changes anything for a method of ordinary size, and a request cannot change either.

Loading a method also checks each sequence, parallel and condition against the inputs the pipes it calls need, which Pipelex finds by walking those pipes. What a pipe needs is worked out once, wherever it is called from, so a method that shares its pipes widely is walked in a time that follows its size. Inside a [loop of pipes](../../building-methods/pipes/pipe-controllers/PipeCondition.md) it also depends on which pipes of the loop the walk came through, so a loop is walked again for each of its pipes, and one whose pipes call each other back in many ways for each set of them. The walks therefore count their steps, one for each pipe they look at and one for each input or stored name they carry from it, against `max_needed_inputs_walk_steps`, with names that are only looked up counting for less, and a method that would take more is refused with [`pipelex.deployment.needed_inputs_walk_budget_exceeded`](../../errors/pipelex/deployment/needed_inputs_walk_budget_exceeded.md), naming the budget. One budget covers all the pipes of a loaded library, however many they are, and the count does not depend on what a run is given, so a validation reports a method past it as its invalid verdict and a run of it is refused before it starts. A run reads what the load worked out and takes no step of its own; a worker, which loads the method without validating it again, counts its own walks against the budget of its own configuration, which should therefore be the same. A method of ordinary size takes a few hundred steps. In a loop whose pipes each call the next one, the steps grow with the square of its length, times the inputs its pipes take and the results they store: ten sequences calling one another take up to a few thousand steps, and a little over forty of them pass the default when each has three inputs and three more steps of its own. A request cannot change the budget.

A description of shapes is bounded the same way. The input and output form descriptors a validation returns describe each pipe's inputs and output as a tree, and the shape of a PipeDocGen step's input that its template is checked against is one too, so a concept whose fields each hold several fields of the next one describes a tree that multiplies at every level. Each description counts its nodes, a concept or class held in several places counted at each of them, and past `max_shape_description_nodes` every further concept or class it reaches is described as unknown: the descriptor's `unknown` node, and an input shape's `any`. The form descriptors of a method's pipes are one description, so the budget runs across all of them, while each input of a PipeDocGen step has its own. Nothing is refused, and a method of ordinary size describes far fewer nodes.

Whatever the maximum, a count is written with at most nine significant digits, leading zeros aside: the parser refuses a longer one before it reads the number, and no configuration or request may set a maximum above 999,999,999.

## How Long Pattern Searches May Take

A `pattern` contract fact is a regular expression an author wrote, searched in values a caller sends and in the examples and defaults the method declares. Each search is stopped after a tenth of a second, and the values of one input share one second ([Inline Structures](../../building-methods/concepts/inline-structures.md)). Neither bounds how many values are searched, so two more budgets, set under `[interpreter.method_limits]`, bound the searches together:

```toml
[interpreter.method_limits]
max_method_load_pattern_search_seconds = 5.0
max_run_input_pattern_search_seconds = 5.0
```

- **`max_method_load_pattern_search_seconds`** bounds the searches of one method load: every example and default its structure fields and input slots declare, judged when the load parses a bundle, builds its concepts and checks its sites. A load that spends it refuses the pattern it was searching as `malformed`, with `method.contract_fact_invalid`, naming the field. One load is one call into the pool of threads that loads run in, so a validation's own load of the bundles a request submits shares one budget, and a value judged twice in the same load is searched once. The dry runs of one in-process validation, the sweep of its pipes and the graph's dry run together, have a budget of the same time for the mocks they build and the values they make of them, apart from the load's: a validation that spends it is refused as one [past its deadline](#how-long-a-validations-dry-runs-may-take) is.
- **`max_run_input_pattern_search_seconds`** bounds the searches of one run's input values in each of the two steps that check them: the shaping of its structured inputs' fields has this budget, and the check of every slot's values at the entry pipe's input gate has it again, so a run spends at most twice it. A value searched once it is spent is refused as not checked, with `input.invalid` at the gate. The shaping and the gate run in a small pool of worker threads, off the event loop, so a run whose inputs take long to check never holds up the other requests a server is answering. On an event loop that takes no callbacks from other threads, such as the deterministic loop running Temporal workflow code, they run inline instead, since a thread's result could not wake the run there. The gate's check never runs there: the gate hands its values to the content generator's `check_input_contracts` leaf, which a runtime running pipes as replayable workflow code runs where wall time is allowed, as an activity whose recorded verdict every replay reads back the same ([the leaves a content generator serves](../../under-the-hood/distributed-content-generation.md#prompts-render-in-the-leaf)).

The values of a run's memory are typed again wherever a step receives the memory in another process, such as a worker rendering a prompt, printing a document or calling a `PipeFunc`, and typing a value searches its patterns again. The values of one memory then share one second, the time the values of one input have, and a value searched once it is spent is refused as not checked. When the typing is part of work that has a budget already, such as reading back what a function returned, it spends that budget instead. The results a `PipeParallel` combines into its output share one second too, as the structure one `construct` composes does.

A budget counts the time its searches take, never the time between them, so a load that fetches a package or a run that reads a stored value spends none of it doing so. The engine stops a search by the processor time of the whole process, so work in other threads can stop one before its limit has passed; such a search is made again for the time left, and a value is refused only once its search has had its full time. A search that ends counts the processor time it took, so the values of a busy process spend no more of a budget than those of an idle one. A pattern an author means is searched in microseconds, so the defaults leave room for hundreds of thousands of values; only a pattern that backtracks catastrophically spends them. A request cannot change either budget.

## How Much a Run's Values May Repeat When Written Out

A value a run builds may hold one part in several places. A `PipeCompose` field written `{ from = "x" }` holds the very value `x` names, so two fields reading one input share it: the run keeps that part once. Writing the value out, as the run's response, its stored results, a prompt or a step of its graph, writes the shared part again wherever it is reached. A chain of steps each copying the previous value into two fields therefore keeps a few objects per step while what is written doubles at every step.

So this runtime counts what writing a value out would repeat beyond the distinct parts it holds, visiting each part once, and refuses past two limits under `[interpreter.method_limits]`:

```toml
[interpreter.method_limits]
max_repeated_values = 1000000
max_repeated_characters = 100000000
```

`max_repeated_values` counts the values written again (each object, list, field value or list item), and `max_repeated_characters` the characters of their text, a text copied into several fields counting again in each, with the names of the fields and the digits of the integers written again. An empty list or tuple counts as a plain value, never as a shared part. Each pipe's output is measured as the pipe ends, before its telemetry span records it, the run's values together when the run ends, before any webhook is told it completed, and again whenever they are written out, since two values may share one part. When the run's graph records its values (`stuff_json_content`), the values it records are measured together as each one is recorded, before it is written out, since the graph writes out every value a node read or wrote, those a `PipeBatch` branch drops when it ends included, and a value copied for a branch, or built again as another type by a `PipeCompose` field, counting as the value it was copied from; a value recorded on several nodes counts once, and so does a `PipeBatch` item or branch result, which the graph writes again in the batched list, the branch's input or the batch's output, and a `PipeParallel` branch result written again in its combined output. A value past either limit fails its run with [`pipelex.deployment.repeated_values_over_limit`](../../errors/pipelex/deployment/repeated_values_over_limit.md), naming the value and the limit. A value that shares nothing repeats nothing and is never refused, however large: the limits bound what sharing adds to what is written, not the size of a run's output. A process that writes values out without loading a configuration is held to the defaults above.

## How Long a Validation's Dry Runs May Take

A validation dry-runs the pipes of the method on mock inputs, every pipe its main pipe reaches, once per node of the main pipe's graph and then as its own root unless a run on the same input signature already succeeded, and draws the method's graph from the main pipe's own dry run. A dry run calls no model, so a method of ordinary size validates in seconds, but a method whose every level runs the level below several times makes its dry runs start many pipe runs, up to `max_pipe_runs` for each pipe it dry-runs (see [Pipe Run Configuration](../config-practical/pipe-run-config.md#pipe-run-budget)), on the event loop of the process that validates it. So the dry runs of one in-process validation, the protocol's `validate` that a host calls on `PipelexRunner`, the API server's `POST /v1/validate`, or a worker validating for it, end within a deadline set under `[interpreter.method_limits]`:

```toml
[interpreter.method_limits]
max_validation_dry_run_seconds = 180.0
```

The deadline counts only the time the dry runs take, the sweep of its pipes and the dry run that draws its graph together, never the time the method takes to load, its fetches included. Past it, the dry run under way is stopped at its next pipe run and the validation is refused with [`pipelex.deployment.validation_deadline_exceeded`](../../errors/pipelex/deployment/validation_deadline_exceeded.md), the invalid verdict, naming the deadline in seconds. So is a validation whose dry runs spend the time their [pattern searches](#how-long-pattern-searches-may-take) may take together, the refusal then naming that time. A request cannot change it, and neither a run of the method nor `pipelex validate` on the command line has such a deadline.

## Project Organization

**Golden rule:** Put `.mthds` files where they make sense in YOUR project. Pipelex finds them automatically.

### Common Patterns

**1. Topic-Based (Recommended for structured projects)**

Keep pipelines with related code:

```
your_project/
├── my_project/
│   ├── finance/
│   │   ├── models.py
│   │   ├── services.py
│   │   ├── invoices.mthds          # With finance code
│   │   └── invoices_struct.py
│   └── legal/
│       ├── models.py
│       ├── contracts.mthds         # With legal code
│       └── contracts_struct.py
├── .pipelex/
└── requirements.txt
```

**Benefits:**

- Related things stay together
- Easy to find pipeline for a specific module
- Natural code organization

**2. Centralized (For simpler discovery)**

Group all pipelines in one place:

```
your_project/
├── my_project/
│   ├── pipelines/          # All pipelines here
│   │   ├── finance.mthds
│   │   ├── finance_struct.py
│   │   ├── legal.mthds
│   │   └── legal_struct.py
│   └── core/
└── .pipelex/
```

**Benefits:**

- All pipelines in one location
- Simple structure for small projects

## Alternative Structures

Pipelex supports flexible organization. Here are other valid approaches:

### Feature-Based Organization

```
your_project/
├── my_project/
│   ├── features/
│   │   ├── document_processing/
│   │   │   ├── extract.mthds
│   │   │   └── extract_struct.py
│   │   └── image_generation/
│   │       ├── generate.mthds
│   │       └── generate_struct.py
│   └── main.py
└── .pipelex/
```

### Domain-Driven Organization

```
your_project/
├── my_project/
│   ├── finance/
│   │   ├── pipelines/
│   │   │   └── invoices.mthds
│   │   └── invoice_struct.py
│   ├── legal/
│   │   ├── pipelines/
│   │   │   └── contracts.mthds
│   │   └── contract_struct.py
│   └── main.py
└── .pipelex/
```

### Flat Organization (Small Projects)

```
your_project/
├── my_project/
│   ├── invoice_processing.mthds
│   ├── invoice_struct.py
│   └── main.py
└── .pipelex/
```

## Loading Process

Pipelex loads your pipelines in a specific order to ensure dependencies are resolved correctly:

### 1. Domain Loading

- Loads domain definitions from all `.mthds` files
- Each domain must be defined exactly once
- Supports system prompts and structure templates per domain

### 2. Concept Loading

- Loads native concepts (Text, Image, Document, etc.)
- Loads custom concepts from `.mthds` files
- Validates concept definitions and relationships
- Links concepts to Python structure classes by name

### 3. Structure Class Registration

- Discovers all classes inheriting from `StructuredContent`
- Registers them in the class registry
- Makes them available for structured output generation

### 4. Pipe Loading

- Loads pipe definitions from `.mthds` files
- Validates pipe configurations
- Links pipes with their respective domains
- Resolves input/output concept references

### 5. PipeFunc Functions

- Locates the module each `PipeFunc` step names by its import path in the step's method tree
- Proves from the module's source, without importing it, that the function is a top-level function carrying the `@pipe_func()` marker
- Imports nothing: a module is imported when a step naming one of its functions first runs

## Custom Functions

A `PipeFunc` step names its function by its import path from the root of the method tree, and the function carries the `@pipe_func()` marker, which takes no argument:

```python
# funcs/processing.py, in the method's folder

from pipelex.system.registries.func_registry import pipe_func
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.stuffs.text_content import TextContent


@pipe_func()
async def my_custom_function(working_memory: WorkingMemory) -> TextContent:
    input_data = working_memory.get_stuff("input_name")
    # Process data
    return TextContent(text=f"Processed: {input_data.content.require_text()}")
```

The step then reads `function_name = "funcs.processing.my_custom_function"`. See [PipeFunc](../../building-methods/pipes/pipe-operators/PipeFunc.md) for the rules, and `pipelex fix function-names` to migrate a method still naming its functions by flat names.

## Validation

After making changes to your pipelines, validate them:

```bash
# Validate all pipelines
pipelex validate --all

# Validate a specific pipe
pipelex validate YOUR_PIPE_CODE

# Show all available pipes
pipelex show pipe --all

# Show details of a specific pipe
pipelex show pipe YOUR_PIPE_CODE
```

## Best Practices

### 1. Organization

- Keep related concepts and pipes in the same `.mthds` file
- Use meaningful domain codes that reflect functionality
- Match Python file names with MTHDS file names (`finance.mthds` → `finance.py`)
- Group complex pipelines using subdirectories

### 2. Structure Classes

- Only create Python classes when you need structured output
- Name classes to match concept names exactly
- Use `_struct.py` suffix for files containing structure classes (e.g., `finance_struct.py`)
- Inherit from `StructuredContent` or its subclasses
- Place structure class files near their corresponding `.mthds` files
- **Keep modules clean**: Avoid module-level code that executes on import (Pipelex imports modules during auto-discovery)

### 3. Custom Functions

- Always use the `@pipe_func()` marker, and name each function in the `.mthds` file by its import path from the method's folder
- Keep the functions' modules inside the method's folder, so they travel with the method
- Use descriptive function names
- Document function parameters and return types
- Keep functions focused and testable
- **Keep modules clean**: A module's top-level code runs when a step naming one of its functions first runs

### 4. Validation

- Run `pipelex validate --all` after making changes
- Check for domain code consistency
- Verify concept relationships
- Test pipes individually before composing them

## Troubleshooting

### Pipelines Not Found

**Problem:** Pipelex doesn't find your `.mthds` files.

**Solutions:**

1. Ensure files have the `.mthds` extension
2. Check that files are not in excluded directories
3. Verify file permissions allow reading
4. Run `pipelex show pipe --all` to see what was discovered

### Structure Classes Not Registered

**Problem:** Your Python classes aren't recognized.

**Solutions:**

1. Ensure classes inherit from `StructuredContent`
2. Check class names match concept names exactly
3. Verify files are not in excluded directories
4. Make sure class definitions are valid Python

### Custom Functions Not Found

**Problem:** `PipeFunc` can't find your function.

**Solutions:**

1. Add the `@pipe_func()` decorator
2. Ensure function signature matches requirements
3. Check function is `async` and accepts `working_memory`
4. Verify function is in a discoverable location

### Validation Errors

**Problem:** `pipelex validate --all` shows errors.

**Solutions:**

1. Read error messages carefully - they indicate the problem
2. Check concept references are spelled correctly
3. Verify pipe configurations match expected format
4. Ensure all required fields are present

## Related Documentation

- [Libraries](../../building-methods/libraries.md) - Understanding method libraries
- [Packages](../../building-methods/packages.md) - Organizing methods into packages
