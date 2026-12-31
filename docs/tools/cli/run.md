---
description: "Execute pipelines from your project library, .mthds bundle files, or installed method packages with optional inputs and outputs."
---

# Run Commands

Execute a pipeline with optional inputs and outputs.

The `run` command has three subcommands depending on where your pipeline is defined:

```bash
pipelex run pipe ...      # Run a pipe from your project's library
pipelex run bundle ...    # Run a pipeline from a bundle file or directory
pipelex run method ...    # Run an installed method package
```

## Run Pipe

```bash
pipelex run pipe <PIPE_CODE> [OPTIONS]
```

Runs a pipe by code from your project's pipe library: the `-L` directories, else `PIPELEXPATH`'s. When no bundle there declares the pipe, the installed method that exports it answers, and the command says which one on stderr. A pipe your library declares always wins over an installed method exporting the same code. Several installed methods exporting a pipe your library does not declare are refused as ambiguous.

**Arguments:**

- `PIPE_CODE` - The pipe code to run

**Options:**

- `--inputs`, `-i` - Path to a JSON or TOML file containing inputs (discriminated by file extension), or inline JSON starting with `{` — see [Input File Formats](#input-file-formats)
- `--output-dir`, `-o` - Directory to save outputs (defaults to `results/`)
- `--save-main-stuff` / `--no-save-main-stuff` - Whether to save the main output to a file
- `--save-working-memory` / `--no-save-working-memory` - Whether to save the full working memory
- `--working-memory-path` - Custom path for the working memory output file
- `--save-csv` - Write the main stuff to this literal CSV path (**not** under `--output-dir`; absolute or `~`/relative paths all work). Requires a flat list output. See [CSV Input & Output](../../building-methods/pipes/csv-input-and-output.md)
- `--no-pretty-print` - Skip pretty printing the main output. On a local run, a text, HTML or JSON output large enough to be [stored](../../features/cloud-storage.md#large-texts) is loaded from storage to be printed, and is printed as its size, location and start when it cannot be read (see [Stored values in the main output](#stored-values-in-the-main-output))
- `--graph` / `--no-graph` - Enable/disable execution graph visualization
- `--graph-full-data` / `--graph-no-data` - Include full data in the graph visualization
- `--dry-run` - Dry-run the pipeline without calling AI providers; no inference credentials are needed
- `--mock-inputs` - Use mock inputs for the pipeline (requires `--dry-run`). On the direct orchestrator, the run reads the files in the inputs you give and uses stand-in texts for those the method names: see [Values That Name a File](../../features/validation-dry-run.md#values-that-name-a-file)
- `--costs` / `--no-costs` - Emit usage (cost) tracing events and render the end-of-run cost report, on by default (see [Cost Tracking](../../features/cost-tracking.md))
- `--orchestrator NAME` - Boot this process under the named orchestrator plugin, such as `temporal`; without it, the run executes in-process (see [Durable Execution](../../reliability/durable-execution.md))
- `--dynamic-output-concept`, `-O` - The concept ref, such as `document_qa.ReferenceCount`, that resolves a pipe whose output is declared `Dynamic`
- `--library-dir`, `-L` - Directory to search for pipe definitions. Can be specified multiple times.
- `--hosted` / `--local` - Run on the hosted Pipelex API or on this machine. Defaults to `[run] execution` (see [Running on the Hosted API](#running-on-the-hosted-api)), else local
- `--base-url` - The origin a hosted run calls, `scheme://host[:port]`. Overrides `PIPELEX_BASE_URL`, which overrides `https://api.pipelex.com`
- `--workspace` - The id (`ws_…`) of the workspace a hosted run goes in, where its local files are uploaded too. Without it, a stored method runs in its own workspace and any other run goes in your organization's Default one (see [Running on the Hosted API](#running-on-the-hosted-api))

**Examples:**

```bash
# Run a pipe by code
pipelex run pipe hello_world

# Run with inputs from JSON file
pipelex run pipe write_weekly_report --inputs weekly_report_data.json

# Run with custom output directory
pipelex run pipe hello_world --output-dir my_output/

# Run without saving or pretty printing
pipelex run pipe my_pipe --no-save-main-stuff --no-pretty-print

# Write a flat list output to CSV (literal path, not under --output-dir)
pipelex run pipe summarize_people --inputs people.json --save-csv summaries.csv

# Dry-run (no AI calls, no credentials needed)
pipelex run pipe my_pipe --dry-run

# Run with custom library directories
pipelex run pipe my_pipe -L ./pipelines -L ./shared_pipes

# Run on the hosted Pipelex API, sending the library
pipelex run pipe my_pipe -L ./pipelines --hosted --inputs data.json
```

## Run Bundle

```bash
pipelex run bundle <PATH> [OPTIONS]
```

Runs a method from a bundle file (`.mthds`) or a method's folder, read through its [method tree](../../building-methods/method-trees.md). A folder is the method rooted at the nearest `METHODS.toml` at or above it, else at the folder itself, and with no `--pipe` the run starts at the manifest's `main_pipe`, or, with no manifest, at the one `main_pipe` its bundles declare; none or several is refused with `Failed to run:` and a message naming each bundle by its path in the tree, which is no verdict on the method, since only the pipe to start at is missing: pass `--pipe`. An inputs file (`inputs.json` or `inputs.toml`) in the folder is auto-detected when `--inputs` is not passed (see [Auto-detection and ambiguity](#auto-detection-and-ambiguity)). A bundle file named alone starts at its own `main_pipe`, and with no `METHODS.toml` at or above its folder its method is that one file, so a step naming a file beside it, such as a `template_file`, is refused: run the folder instead, or add a `METHODS.toml`.

The run prints the digest of the tree it read with its recap, listed once, before its bundle is read, and loaded from that same listing, and records the tree as `method_tree.json` in its output folder (see [The results directory](#the-results-directory)). A file of the tree edited after that listing is refused as an invalid method naming the file, rather than loaded.

**Arguments:**

- `PATH` - Path to a `.mthds` bundle file or a method's folder

**Options:**

- `--pipe PIPE_CODE` - Run a specific pipe, as `pipe_code` or `domain.pipe_code` (defaults to the method's main pipe)
- `--inputs`, `-i` - Path to a JSON or TOML file containing inputs (discriminated by file extension), or inline JSON starting with `{` — see [Input File Formats](#input-file-formats)
- `--output-dir`, `-o` - Directory to save outputs
- `--save-main-stuff` / `--no-save-main-stuff` - Whether to save the main output
- `--save-working-memory` / `--no-save-working-memory` - Whether to save the full working memory
- `--working-memory-path` - Custom path for the working memory output file
- `--save-csv` - Write the main stuff to this literal CSV path (**not** under `--output-dir`; absolute or `~`/relative paths all work). Requires a flat list output. See [CSV Input & Output](../../building-methods/pipes/csv-input-and-output.md)
- `--no-pretty-print` - Skip pretty printing the main output. On a local run, a text, HTML or JSON output large enough to be [stored](../../features/cloud-storage.md#large-texts) is loaded from storage to be printed, and is printed as its size, location and start when it cannot be read (see [Stored values in the main output](#stored-values-in-the-main-output))
- `--graph` / `--no-graph` - Enable/disable execution graph visualization
- `--graph-full-data` / `--graph-no-data` - Include full data in the graph visualization
- `--dry-run` - Dry-run the pipeline without calling AI providers; no inference credentials are needed
- `--mock-inputs` - Use mock inputs for the pipeline (requires `--dry-run`). On the direct orchestrator, the run reads the files in the inputs you give and uses stand-in texts for those the method names: see [Values That Name a File](../../features/validation-dry-run.md#values-that-name-a-file)
- `--costs` / `--no-costs` - Emit usage (cost) tracing events and render the end-of-run cost report, on by default (see [Cost Tracking](../../features/cost-tracking.md))
- `--orchestrator NAME` - Boot this process under the named orchestrator plugin, such as `temporal`; without it, the run executes in-process (see [Durable Execution](../../reliability/durable-execution.md))
- `--dynamic-output-concept`, `-O` - The concept ref, such as `document_qa.ReferenceCount`, that resolves a pipe whose output is declared `Dynamic`
- `--library-dir`, `-L` - Directory to search for additional pipe definitions. Can be specified multiple times.
- `--hosted` / `--local` - Run on the hosted Pipelex API or on this machine. Defaults to `[run] execution` (see [Running on the Hosted API](#running-on-the-hosted-api)), else local
- `--base-url` - The origin a hosted run calls, `scheme://host[:port]`. Overrides `PIPELEX_BASE_URL`, which overrides `https://api.pipelex.com`
- `--workspace` - The id (`ws_…`) of the workspace a hosted run goes in, where its local files are uploaded too. Without it, a stored method runs in its own workspace and any other run goes in your organization's Default one (see [Running on the Hosted API](#running-on-the-hosted-api))

**Examples:**

```bash
# Run a bundle file (uses its main_pipe)
pipelex run bundle my_bundle.mthds

# Run a pipeline directory
pipelex run bundle pipelines/invoice_processor/

# Run a specific pipe from a bundle
pipelex run bundle my_bundle.mthds --pipe extract_invoice

# Run with inputs
pipelex run bundle my_bundle.mthds --inputs invoice_data.json

# Run with execution graph
pipelex run bundle my_bundle.mthds --graph

# Run on the hosted Pipelex API
pipelex run bundle my_bundle.mthds --hosted
```

## Run Method

```bash
pipelex run method <NAME> [OPTIONS]
```

Runs a pipeline from a method package: an installed one, one in a local directory, one published at an address, or, on a hosted run, one stored on the hosted platform.

**Arguments:**

- `NAME` - The name of the installed method to run, the path of a local method directory, a method address (`github.com/owner/repo[/name][@tag]`), or a GitHub URL — see [Run a Method by Address](run-by-address.md). On a hosted run, also a stored method's catalog id (`mt_…`)

**Options:**

- `--pipe PIPE_CODE` - Run a specific pipe within the method (defaults to the method's main pipe)
- `--inputs`, `-i` - Path to a JSON or TOML file containing inputs (discriminated by file extension), or inline JSON starting with `{` — see [Input File Formats](#input-file-formats)
- `--output-dir`, `-o` - Directory to save outputs (defaults to `results/` inside the method's directory; for a method fetched by address, and on a hosted run for an address or a catalog id, `results/` under your current working directory — see [Run a Method by Address](run-by-address.md))
- `--save-main-stuff` / `--no-save-main-stuff` - Whether to save the main output
- `--save-working-memory` / `--no-save-working-memory` - Whether to save the full working memory
- `--working-memory-path` - Custom path for the working memory output file
- `--save-csv` - Write the main stuff to this literal CSV path (**not** under `--output-dir`; absolute or `~`/relative paths all work). Requires a flat list output. See [CSV Input & Output](../../building-methods/pipes/csv-input-and-output.md)
- `--no-pretty-print` - Skip pretty printing the main output. On a local run, a text, HTML or JSON output large enough to be [stored](../../features/cloud-storage.md#large-texts) is loaded from storage to be printed, and is printed as its size, location and start when it cannot be read (see [Stored values in the main output](#stored-values-in-the-main-output))
- `--graph` / `--no-graph` - Enable/disable execution graph visualization
- `--graph-full-data` / `--graph-no-data` - Include full data in the graph visualization
- `--dry-run` - Dry-run the pipeline without calling AI providers; no inference credentials are needed
- `--mock-inputs` - Use mock inputs for the pipeline (requires `--dry-run`). On the direct orchestrator, the run reads the files in the inputs you give and uses stand-in texts for those the method names: see [Values That Name a File](../../features/validation-dry-run.md#values-that-name-a-file)
- `--costs` / `--no-costs` - Emit usage (cost) tracing events and render the end-of-run cost report, on by default (see [Cost Tracking](../../features/cost-tracking.md))
- `--orchestrator NAME` - Boot this process under the named orchestrator plugin, such as `temporal`; without it, the run executes in-process (see [Durable Execution](../../reliability/durable-execution.md))
- `--dynamic-output-concept`, `-O` - The concept ref, such as `document_qa.ReferenceCount`, that resolves a pipe whose output is declared `Dynamic`
- `--library-dir`, `-L` - Directory to search for additional pipe definitions. Can be specified multiple times.
- `--hosted` / `--local` - Run on the hosted Pipelex API or on this machine. Defaults to `[run] execution` (see [Running on the Hosted API](#running-on-the-hosted-api)), else local
- `--base-url` - The origin a hosted run calls, `scheme://host[:port]`. Overrides `PIPELEX_BASE_URL`, which overrides `https://api.pipelex.com`
- `--workspace` - The id (`ws_…`) of the workspace a hosted run goes in, where its local files are uploaded too. Without it, a stored method runs in its own workspace and any other run goes in your organization's Default one (see [Running on the Hosted API](#running-on-the-hosted-api))

**Examples:**

```bash
# Run an installed method
pipelex run method invoice_extractor

# Run a specific pipe within a method
pipelex run method invoice_extractor --pipe extract_amounts

# Run with inputs
pipelex run method invoice_extractor --inputs invoice_data.json

# Run a method fetched by address from a public GitHub repository, pinned at a tag
pipelex run method github.com/Pipelex/methods/documents@v0.1.0 --pipe extract_document_text

# Run a published method on the hosted Pipelex API, which resolves the address itself
pipelex run method github.com/Pipelex/methods/text_stats@v0.2.0 --hosted --inputs '{"text": "Hello world."}'

# Run a method stored on the hosted platform, by its catalog id
pipelex run method mt_abc123 --hosted --inputs data.json

# Run a published method on the hosted Pipelex API, in one workspace of your organization
pipelex run method github.com/Pipelex/methods/text_stats@v0.2.0 --hosted --workspace ws_abc123 --inputs '{"text": "Hello world."}'
```

## Running on the Hosted API

Without a `[run] execution` setting, a run executes on this machine, with the inference backends configured in `.pipelex/inference/` and your own provider keys. It can execute on the hosted Pipelex API instead, which needs only a Pipelex API key: no provider key and no inference configuration on this machine, since a hosted run boots nothing locally. [`pipelex init`](init.md#where-your-runs-execute) writes the setting from your answer, and the answer Enter takes is the hosted Pipelex API.

Where a run executes is decided in this order:

1. `--hosted` or `--local` on the command.
2. `[run] execution` in `.pipelex/pipelex.toml` (`"local"` or `"hosted"`; the project's file over the one in `~/.pipelex/`), which [`pipelex init`](init.md#where-your-runs-execute) writes from your answer, see [Run Configuration](../../configuration/config-practical/run-config.md).
3. Local.

A hosted run still reads the configuration files to decide this. When one of them is out of date, written for an earlier release, it is carried forward in memory, and the run says so on stderr before it starts, naming the file and its remedy, `pipelex migrate` (see [`pipelex migrate`](migrate.md)), as a local run does when it starts.

The key is read from `PIPELEX_API_KEY`. [`pipelex login`](login.md) gets a key through your browser and saves it in `~/.pipelex/.env` (or in the `.env` of the directory `PIPELEX_HOME` names), which Pipelex loads at startup, followed by the `.env` of the working directory when there is one. When the key was checked against another API than the one that file names on its own, the login saves that `PIPELEX_BASE_URL` beside the key, so the key goes to the API it belongs to from any shell. The run goes to `--base-url` when given, else to `PIPELEX_BASE_URL`, else to `https://api.pipelex.com`. Either value must be an origin, `scheme://host[:port]` with `http` or `https` and no path such as `/v1`; anything else is refused before a request is sent, naming the setting it came from.

**The `.env` files win over your shell.** Each `.env` file Pipelex loads, the home one and the working directory's once you [trust the folder](../../configuration/project-trust.md), replaces the variables it sets, so for `PIPELEX_API_KEY`, `PIPELEX_BASE_URL` or any other variable, the working directory's `.env` wins over `~/.pipelex/.env`, which wins over a value exported in your shell: an exported value is read only when neither file sets the variable. To replace the saved key, run `pipelex login` again; to use another key, or another origin, in one directory, set it in that directory's `.env`.

Every request a hosted run sends names its client in its `User-Agent` as `pipelex-cli/<version>`, followed by the versions of the pipelex-sdk and mthds clients it runs on and by this machine's Python version, operating system and processor architecture (`python/<x.y.z> (<os>; <arch>)`), so the hosted API counts it as a CLI run; the header carries no key and nothing that identifies you.

**What a hosted run sends** is what a local run would load:

- `run bundle` sends the bundle, then every `.mthds` file of its library directories' method trees (the method's folder for `run bundle <dir>`, then `-L`; for a bundle file with no `-L`, `PIPELEXPATH`), each once, so a bundle the membership rule keeps out is never sent. Without `--pipe`, the pipe is the one a local run would start at: the bundle's `main_pipe`, or for a folder the method's, selected here as a local run selects it and sent as `domain.pipe_code`, so the hosted API starts at that pipe even when another domain sent with it defines the same code.
- `run pipe` sends every `.mthds` file of its library directories: `-L`, else `PIPELEXPATH`. When they do not declare the pipe, the installed method exporting it is sent, with `-L`. With none of them, the run is refused and asks for `-L`.
- `run method` sends an installed or local method's files. A published address goes as a reference and a catalog id (`mt_…`) as an id, both resolved by the hosted API: nothing is fetched or read locally, `-L` is refused with them, and a relative `--inputs` path resolves against the working directory rather than the method's. A method installed under a name spelled like a catalog id, such as `mt_reports`, is that installed method, not an id.

The files go as one method tree, the MTHDS protocol's `files` map, which the hosted API reads for both the signature and the run: each bundle under its path in its method's tree, so the method's own bundles keep the paths they have in its folder, a tree nested in that folder keeps its place there, and each library directory beside the method goes under a top-level folder of its own, named after the directory, numbered when that name is already taken (`shared-2/`), or `library-1/` when the name is not one a method tree may hold, such as a hidden directory's. A tree of 256 KiB or less travels inline; a larger one travels by the hash of each file, once the files the hosted API does not hold yet are uploaded, and nothing of the run starts when that upload fails: the next step says to run again, or to report a file the hosted API's storage refused, which running again does not change.

Only the `.mthds` files are sent. A PipeFunc's Python function, Python structure classes, the package manifest `METHODS.toml` and the packages a bundle calls through a dependency alias (`alias->domain.pipe_code`) stay on this machine, and the hosted runner does not have them, so a local bundle or method that relies on any of them runs with `--local`. A published method run by its address is not limited this way: the hosted runner fetches the whole package itself (see [Python in fetched methods](run-by-address.md#python-in-fetched-methods-the-hosted-rule)).

**Local files in the inputs** are uploaded before the run. A path at a document or image input (compact, as `"invoice.pdf"`, or as the `url` of a document or image object, in a list or nested in a structure) is uploaded, and the run receives its storage URI instead. A relative path written in an inputs file resolves against that file's directory, as on a local run, and a `file://` URI is read as the path it names. A text that reads like a file name at any other input is left as text, and that includes a `.csv` path given to a structured-list input: it is not uploaded, the hosted runner receives a path it cannot read, so give the rows as a JSON list instead, or run with `--local`. `http(s)://` URLs, whatever the case of the scheme, are passed through for the hosted API to fetch, and an explicit `null`, such as an optional image left out, reaches the run as `null`.

The method's signature, which says where a file sits, is read from the hosted API only when some value of the inputs, at any depth, names an existing file on this machine (from the inputs file's directory or the working directory). Inputs naming none go straight to the run. When the signature is read, a method that does not load is refused there, before any run starts, with the faults the hosted API lists, each located by its file's path in the tree sent. A method that calls another method by its address (`github.com/…`) cannot have its signature read yet, since the signature is read with only the packages the request sends and a hosted run sends none, so a local file cannot be uploaded for it: the run is refused before it starts, naming the package, and the file has to be given as an `https://` URL instead. The same method runs with inputs that name no local file, the hosted API fetching the package itself.

**The workspace the run goes in** holds its inputs and its outputs, and a stored file given as an input must be in it. Name it by its id with `--workspace ws_…`: the run goes there, and the local files named in the inputs are uploaded there. You must be a Builder or a Workspace admin of it. Without `--workspace`, a local method, and a published one run by its address, go in your organization's Default workspace.

A method stored in your organization (`mt_…`) always runs in its own workspace, so it needs no `--workspace`, with one exception: local files are uploaded to the Default workspace unless you name another one, so to give a local file to a stored method of another workspace, name the method's workspace. Naming a workspace the method is not in is refused, after the local files were uploaded to it.

The hosted API refuses, before any run starts, a workspace that does not exist or that you are not in (`pipelex.org.not_found`), one where your role does not let you start the run (`auth.forbidden`), another workspace than the stored method's, and an input naming a stored file of another workspace, or one you may not read (both `request.invalid`). The command says which it was, naming the workspace or the input, and what to change. A workspace belongs to the hosted platform: `--workspace` is refused on a run that executes locally, and when it is empty, and a self-hosted Pipelex API server ignores it.

**What it saves** goes where a local run saves its outputs, in `<output-dir>/<label>_output_NN/`: `main_stuff.json` (and `main_stuff.md` when the main output is text), `working_memory.json`, and `graphspec.json` when the hosted API returned the run's graph, with the three files that describe its data beside it, which [`pipelex graph render`](../../features/execution-graph.md) turns into a viewer. The label is the pipe that ran, or, for a method run by its address or its catalog id without `--pipe`, the last segment of the address or the id itself, as in `mt_abc123_output_01/`. The run id is printed as soon as the hosted API acknowledges the run, as `Run <id> started on the hosted API`, and again with the recap.

**A long text in the output** is printed and saved as its text. The hosted API answers a `Text`, `Markdown`, `Html` or `JSON` value of the main output that is long enough to be [stored](../../features/cloud-storage.md#large-texts) as its reference, `{url, size, mime_type, preview}`, and the command loads each one through pipelex-sdk before it prints the output or saves it, so `main_stuff.json` holds the value itself and `main_stuff.md` the text of a Text output. `working_memory.json` is saved as the hosted API answered it, each stored text still its reference. A text that cannot be loaded never fails a run that completed: the output is printed and saved as the hosted API answered it, the text as its reference with its size, MIME type and preview, no `main_stuff.md` is written, the recap says `Hosted run completed, but a stored text of its output was not loaded`, and stderr then reports which text it was, where it is stored and why it could not be loaded, as its problem. The exit code stays `0`. `pipelex-agent run --runner hosted` loads the output the same way, keeps the reference of a text it cannot load, and names that text in its envelope's `warnings` (see [Agent CLI](agent-cli.md#running-on-the-hosted-api)).

**A bundle that holds a secret is never sent.** A `.mthds` file that looks like a secret, such as one with an API key written in it, refuses the command before anything of the method is sent, and the refusal names the file and says why.

**An output that is absent**, which a method declares `?` or `??`, is printed as the reason the value is missing, and the exit code is `0`.

**When you interrupt it** with Ctrl-C, the command stops waiting, but a run the hosted API acknowledged keeps going and is paid for: the command prints its run id, so you can look it up on app.pipelex.com, and exits with `130`. Interrupted before the acknowledgement, it says that a run may have started if the request had reached the hosted API, and to check the run history before running again.

**What it refuses**: `--dry-run`, `--mock-inputs`, `--orchestrator`, `--save-csv`, `--costs` / `--no-costs` and `--graph-full-data` / `--graph-no-data` steer this machine's runtime, which a hosted run never boots, so each is refused with a message pointing at `--local`. `--base-url` and `--workspace` on a run that executes locally are refused too. A run that sends a local method's files lists them under the limits this machine's configuration sets, so a configuration that does not validate, or a file of it that is not valid TOML, refuses the run with `Failed to run:` and what to fix, before anything is sent.

**When it fails**, the command prints the failure's problem, the one `pipelex-agent run --runner hosted` reports: its title and its detail, the next step, its code with the domain that acts on it and whether running again can help, the request id to quote, the run, and the faults it lists, one per line with their location. The problem is the hosted API's own when it answered one, with its own next step, except for a refusal about workspaces, whose next step names `--workspace`. An answer that is no problem document, such as a gateway's, is read from its status: a refused or missing key points at `PIPELEX_API_KEY` and `pipelex login`, a route the server does not serve at the base URL, and a throttle or an unavailable server says to run again later. A run that started and failed prints its own problem below, as "The run's own problem", with the faults of a method refused as it loaded, and pipelex's own advice prints as the tip. Once the hosted API has acknowledged the run, the failure also prints the run id: a run that failed, one that outlived the wait, one that completed without a main output, and one whose result could not be read, because the network or the hosted API failed while the run was being followed. That last one may still be running and is paid for, so look it up by its id on app.pipelex.com rather than running the command again. A connection lost on the request that runs the method is not reported as a network failure either, unless it proves that request never left this machine: the hosted API may have created the run before the connection failed, and its id never arrived, so check the run history before running again. Only a failure that proves no run was asked for points at the network and the base URL: a connection that could not be made, or one lost on a request sent before the run's, such as the check of which files of a large tree the hosted API holds. A server that keeps no runs to poll, such as a self-hosted runner, is run on the blocking route, and one that declines that route too started no run, so the next step points the base URL at a server that keeps runs. The exit code is `1`.

**A self-hosted Pipelex API server**, such as the [Pipelex API server](../../api-server/index.md) run from its Docker image, is reached the same way, by pointing `--base-url` or `PIPELEX_BASE_URL` at its origin (`http://localhost:8081`, without `/v1`). `PIPELEX_API_KEY` is sent to it as the bearer token, so set it to the key that server expects when it requires one. Such a server runs your methods, but it does less than the hosted Pipelex API:

- It keeps no runs, so the run goes through its blocking route, and the run id is printed only with the recap, never at the start.
- It takes no uploads, so a local file named in the inputs is refused, with a next step saying to give it as an `http(s)://` URL.
- It has no catalog, so a catalog id (`mt_…`) is refused. A published address is fetched by the server itself.

## Input File Formats

An inputs file is a dictionary whose keys are input variable names, and each value is interpreted **against the pipe's declared signature** — so you provide the values directly (a string, a number, an object) and Pipelex types them as the declared concept. See [Providing Inputs](../../building-methods/pipes/provide-inputs.md) for the full model, including the explicit `{concept, content}` escape hatch. Pipelex accepts **both JSON and TOML**, discriminated by the file extension:

- A `.toml` suffix is parsed as TOML.
- Every other value — `.json`, no extension, anything else — is parsed as JSON.

There is no content sniffing: the extension alone decides. Inline JSON passed to `--inputs` (a value starting with `{`) stays JSON-only.

An input declared optional (`?`) on the entry pipe may be omitted — the run records a `not_provided` absence for it instead of failing (see [Understanding Optionality](../../building-methods/pipes/understanding-optionality.md)).

Both formats produce the same input dictionary for the value types they share, so the [PipelineInputs shapes](../../building-methods/pipes/provide-inputs.md) apply to both — with one structural exception: JSON `null` has no TOML equivalent (TOML has no null type).

### JSON

Provide each value directly — a string, a number, an object — and it is typed as the input's declared concept:

```json
{
  "instructions": "simple string value",
  "priority": 3,
  "client": { "name": "Acme Corp", "country": "France" }
}
```

To override or disambiguate a concept, wrap a value in the explicit `{concept, content}` envelope (`{"concept": "domain_code.ConceptName", "content": {...}}`) — see [Providing Inputs](../../building-methods/pipes/provide-inputs.md#the-explicit-format-escape-hatch).

### TOML

The same inputs in TOML. TOML's multi-line strings (`"""..."""`) make text-heavy inputs far more pleasant to author than escaped JSON:

```toml
instructions = """
Focus on payment terms.
Flag anything that looks unusual.
"""

priority = 3

[client]
name = "Acme Corp"
country = "France"
```

!!! tip "TOML temporal literals are native `Date` / `Time` inputs"
    A top-level TOML date or datetime literal (e.g. `hearing = 2026-09-01` or `departure = 2026-07-07T15:40:00+02:00`) maps directly to the native [`Date`](../../building-methods/concepts/native-concepts.md) concept — the offset is kept when stated. A bare *time-of-day* literal (`opening = 09:00:00`) maps to the native `Time` concept; it never silently becomes a `Date` (a time alone has no date to attach to, so shaping a `Time` into a `Date` slot fails the compatibility check).

### Auto-detection and ambiguity

`run bundle <dir>` auto-detects a default inputs file inside the directory when `--inputs` is omitted: it looks for `inputs.json`, then `inputs.toml`. If **both** exist, the run fails with an ambiguity error asking you to pass `--inputs` explicitly — passing `--inputs` always bypasses auto-detection.

The file it finds must be a regular file, and it is read without following a link. A symbolic link of either name, a folder or any other entry fails the run with an `AutoDetectedInputsFileError` naming it, so a method you checked out cannot point its `inputs.json` at data outside its folder, even when its `.gitignore` keeps the link out of its [method tree](../../building-methods/method-trees.md#what-a-tree-holds); a link the tree holds refuses the tree itself, as any symbolic link in a method tree does. Replace the link with the file itself, or name the file with `--inputs`, which reads a link as given.

The paths written inside the file are not limited to the folder: they can name any file you can read. Look at them before you run a method you did not write, since the run reads those files and a hosted run uploads them. See [An inputs file you did not write](../../building-methods/pipes/provide-inputs.md#an-inputs-file-you-did-not-write).

## Output Format

The output JSON contains the complete working memory after pipeline execution, including all intermediate results and the final output.

### The results directory

Each run that saves anything gets its own numbered directory under `--output-dir` (`results/<pipe_code>_output_01/`, then `_02`, and so on), named after the pipe's own code even when it was named as `domain.pipe_code` or through a dependency's alias, on a hosted run too. The directory holds a `.gitignore` ignoring everything in it, so a run started from inside a method's folder never adds its outputs to the method's tree. A local run of a bundle or a folder also writes `method_tree.json` there, the record of the [method tree](../../building-methods/method-trees.md#limits-and-the-tree-digest) it read: its digest, its root on this machine, its entry and each file's path, hash and size. With `--save-working-memory` it holds `working_memory.json`, with `--save-main-stuff` the `main_stuff.*` renders, and with `--graph` the graph outputs that `graphs_inclusion` enables: `graphspec.json`, the Mermaid code and viewer, and the ReactFlow viewer, which [contains the method's source](../../under-the-hood/execution-graph-tracing.md#reactflow-html), so sharing that page shares the method. When the main output is a Document, an Image or an Audio, `--save-main-stuff` also copies the file itself into the directory under its own name, so a PDF that a [`PipeDocGen`](../../building-methods/pipes/pipe-operators/PipeDocGen.md) step produced lands as `invoice-INV-2026-0142.pdf` and opens with a double-click, and the run prints its path. It never replaces a file the run writes in the directory: a file whose name is taken, such as a document passed through from an earlier run as `main_stuff.json`, is saved as `main_stuff-1.json`. A dry run produces no file, so it copies nothing. A file a step names with [`output_filename`](../../building-methods/pipes/index.md#naming-the-files-a-step-produces) is copied under that name. When the run has a [result line](../../building-methods/packages.md#result-line), the one line wording what it produced, the run prints it on stderr as `Result: <line>`, with any control character escaped (`\x1b` for an escape byte) since the line words the method's output, and writes it as it is to `result_line.txt` in the directory when the run saves anything, listed with the saved files, or warns when the directory refuses it; a dry run computes the line from its mock values and prints it as `Result (dry run, from mock values): <line>`; a main output file is never saved under that name, nor as `working_memory.json`. In `working_memory.json` each stuff names its concept by ref — `{"stuff_code": …, "stuff_name": …, "concept": "<domain>.<Code>", "content": …}` — and carries no concept definition; see [Working Memory](../../building-methods/pipes/working-memory.md#in-memory-and-on-the-wire).

Beside `graphspec.json`, and gated by the same `graphspec_json` flag, the run writes the three files that describe the data the graph carries:

- `pipe_io_contracts.json` - each pipe's input and output contract, with the JSON Schema of its output
- `input_form.json` - each pipe's input-form descriptor
- `output_form.json` - each pipe's output-form descriptor

They are the same artifacts a validation report returns under those names, keyed by namespaced `pipe_ref` for every pipe in the library the run executed against, and they are what a graph viewer needs to show a data node's value rather than only the concept's structure: `reactflow.html` embeds those of the graph's own pipes, and the VS Code extension and `pipelex graph render` read the files from the graphspec's own directory, so keep them beside a graph you move. A run with `--no-graph` writes none of them. See [Execution Graph Tracing](../../under-the-hood/execution-graph-tracing.md#outputs).

!!! warning "HTML results are untrusted"
    `main_stuff.html` and the HTML tab of `main_stuff_viewer.html` can hold markup and scripts that came from the method, its inputs or a web page it read. Pipelex does not protect whoever opens them: see [HTML results are untrusted](../../building-methods/concepts/native-concepts.md#html-results-are-untrusted).

### Stored values in the main output

A main output may hold a `Text`, `Markdown`, `Html` or `JSON` value that lives in storage, a large text a step produced or a text input given as a URL and copied into the output unread (see [Large texts](../../features/cloud-storage.md#large-texts)). Before it prints the output or saves it with `--save-main-stuff`, with or without `--no-pretty-print`, a local run loads every such value under the run's read scope, so it prints and saves the values themselves; a structure's `main_stuff.json` keeps each stored value as its reference, `{url, size, mime_type, preview}`, as a delivery's result files do. A value it cannot load, such as a local file that is gone or a URL that no longer answers, never fails a run that succeeded: it prints as its kind, size, location and start, `main_stuff.json` keeps its reference, `main_stuff.md`, `main_stuff.html` and `main_stuff_viewer.html` describe it the same way, and the command warns that the output holds values it could not load. The same goes for an output your runtime's [work policy](../../under-the-hood/work-policy-plugins.md) refuses to render: the files, and the terminal, state its reason and what to change. `pipelex-agent run` loads and renders the output the same way. A hosted run loads the stored texts of its main output too, as [Running on the Hosted API](#running-on-the-hosted-api) says.

### Long Markdown in the main output

A local run formats the `Markdown` values of its main output as HTML up to the limit `[runtime.markdown_conversion]` sets, about 500,000 characters by default (see [MarkdownContent](../../building-methods/concepts/native-concepts.md#markdowncontent)). Past it, the run still succeeds and saves its files: `main_stuff.html` and the HTML tab of `main_stuff_viewer.html` show the output's Markdown as plain text, with a line saying so, and the output printed in the terminal shows as written a `Text` or `Markdown` value that passes the limit with the values printed before it. `pipelex-agent run` does the same with the `html` it returns.

The viewer page has a limit of its own, the [budget of one template render](../../under-the-hood/template-sandbox.md#the-render-budget), since it holds the output as JSON, as HTML and as text. An output of millions of characters can pass it. `pipelex run --save-main-stuff` builds the page before it writes any `main_stuff` file, so it then exits with code `1`, as `input.too_large`, and saves none of them, though the output has already been printed in the terminal unless `--no-pretty-print` is set. `pipelex-agent run` builds no viewer page and returns such an output whole.

When a [work policy plugin](../../under-the-hood/work-policy-plugins.md) is installed and refuses the text of the output, the run still succeeds: `main_stuff.json` is written without indentation, and each other file whose text it refuses holds the policy's reason and advice.

### Absent main output

A run whose main output resolves as a recorded absence (an optional `?` output that produced nothing — e.g. a `PipeCondition` `continue` outcome, a skipped producer, or a failure tolerated by a `??` output) is a **successful** run, with exit code 0. The CLI prints the reason the value is missing, and `--save-main-stuff` writes an explicit absence artifact instead of a value dump: `main_stuff.json` is the [absence document](../../building-methods/pipes/understanding-optionality.md#absence-records-and-provenance), marked `"_absent": true`, and `main_stuff.md` is a human-readable summary including the provenance chain (no HTML render or interactive viewer is produced — there is nothing to view). `--save-csv` fails with an explicit error and a non-zero exit code, the same way it does for any main output that is not a flat list — there is no tabular value to save.

A main output declared `X?[]` is a list whose items may be missing. The run succeeds, `main_stuff.json` holds an absence document in the place of each missing item, and `--save-csv` writes the items that exist, or fails when one is missing because of a failure. See [Lists whose items may be missing](../../building-methods/pipes/understanding-optionality.md#lists-whose-items-may-be-missing).

## An Invalid Bundle

A run loads its bundle before any pipe runs, and refuses an invalid one there, before spending anything. The refusal is reported the way [`pipelex validate`](validate.md) reports the same bundle: the grouped invalid-bundle panel, with one located item per refusal (its pipe, its field, its message and its suggested fix when it has one), and exit code `1`. A bundle file run on its own is loaded from its text, so the items of a refusal found while loading it name no file, and the panel names the bundle instead; a bundle that does not parse when `run bundle` looks for its `main_pipe` (no `--pipe`) names its file on the item too. That holds whether the parse or the load refuses the bundle, and for a refusal found while loading a library directory you pass with `-L` (or the method's folder, for `run bundle <dir>`). When the items carry automatic fixes, the panel names the `pipelex fix bundle` command that applies them. The panel goes to stderr, as every failure's report does.

## A Failed Run

A run that fails prints its problem: the failure's message, then the problem's title, its next step, its code with its domain and retry verdict, and its location, the pipe that failed and its path from the entry pipe, followed by the error's advice as a tip when it gives one, and exits with code `1`. A failure with a panel of its own, a model that is not available or a model choice that cannot be read, prints that panel, which carries the same rows. An unexpected failure is printed the same way, its message capped, and logged by its code, the classes along its cause chain and the frames it went through, by module, line and function; pass `--traceback` for its stack trace. The report and the stack trace go to stderr whatever `console_print_target` says, so stdout keeps only what the run produced.

## Related Documentation

- [Executing Pipelines](../../building-methods/pipes/executing-pipelines.md)
- [Providing Inputs to Pipelines](../../building-methods/pipes/provide-inputs.md)
- [CSV Input & Output](../../building-methods/pipes/csv-input-and-output.md)
- [Design and Run Pipelines](../../building-methods/pipes/index.md)
