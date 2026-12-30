---
title: "Packages"
description: "Use `METHODS.toml` to give a method package an identity and define which pipes it exports. Learn the current public `mthds package` workflow."
---

# Packages

A **package** is a collection of `.mthds` bundles with a `METHODS.toml` manifest at the project root. The manifest gives the package an identity and defines which pipes are exported to the outside world.

!!! info "Opt-in packaging"
    If your project has no `METHODS.toml`, Pipelex still loads your local bundles. Packaging is optional.

## What the Manifest Does

`METHODS.toml` currently serves two main purposes:

- **Identity**: give the package an address, version, and description
- **Visibility**: declare which pipes are exported through `[exports]`

## The Package Manifest: `METHODS.toml`

Here is a representative manifest:

```toml
[package]
address = "github.com/acme/legal-tools"
version = "1.0.0"
description = "Legal document analysis and contract review methods."
authors = ["Acme Corp"]
license = "MIT"
mthds_version = ">=0.8.0"

[exports.legal.contracts]
pipes = ["extract_clause", "analyze_contract"]

[exports.scoring]
pipes = ["compute_weighted_score"]
```

### Field Reference

| Field | Required | Description |
|-------|----------|-------------|
| `address` | Yes | Package address following a hostname/path pattern such as `github.com/org/repo` |
| `version` | Yes | Semantic version such as `1.0.0` or `2.1.3-beta.1` |
| `description` | Yes | Human-readable package description |
| `name` | No | Optional short method name |
| `display_name` | No | Optional human-readable name, such as `Slide Designer`; a run of the package fetched by its address records it in its provenance |
| `authors` | No | List of author names |
| `license` | No | License string such as `MIT` |
| `main_pipe` | No | Optional main pipe code |
| `mthds_version` | No | Required MTHDS version constraint |
| `categories` | No | The categories a catalog can offer the method under, like tags, as lowercase slugs such as `human-resources`. An entry that does not match `^[a-z0-9]+(-[a-z0-9]+)*$` refuses the manifest, while a value no catalog knows never does |
| `result_line` | No | A Jinja2 template wording a finished run of the main pipe in one line; requires `main_pipe` (see [Result line](#result-line)) |
| `examples` | No | Tree paths of JSON files of example inputs for the main pipe; requires `main_pipe` (see [Example inputs](#example-inputs)) |

### Result Line

`result_line` words what a run produced in one line, such as `result_line = "{{ output.clauses | length }} clauses, {{ output.verdict }}"`. Its only variable is `output`, the main pipe's output as the wire carries it: an object, or an array for a plural output. A field always wins over a name Python's dictionaries answer with, so `{{ output.items }}` reads a field named `items`; without a field of that name, `output.items()`, `keys()`, `values()` and `get()` work as on a dictionary. A template that does not parse, or reads any other variable, refuses the method as `method.package_invalid` with the reason `result_line_invalid`, and so does an empty one; a `result_line` without `main_pipe` gives the reason `result_line_without_main_pipe`.

At the end of a run that starts at the main pipe and ends with a value, the runtime renders the template against the output and collapses its white space into one line. When the template fails to render, whatever the reason, a refusal of the template sandbox or a filter refusing this run's value included, or gives nothing, or the manifest writes none, the line is derived from the output's field marked with the `verdict` [part hint](concepts/intent-hints.md) that holds a choice: its label, else its value, or, for a list of such records, the count of each, joined with ` · `, such as `3 Approved · 1 reject`. A run with neither has no line. A result line never fails a run: a failure is a warning in the log. The line is the manifest's however the method is loaded: from its folder, as a bundle file run alone under it, as bundles sent with the method's files, or rebuilt in a worker from the library the runner loaded, and a load holding several packages words each package's main pipe with its own manifest. The line rides the run's output as `result_line`: on the API's run response, in `pipelex-agent run`'s output file, and in `result_line.txt` in `pipelex run`'s output folder, which also prints it.

### Example Inputs

`examples` lists files of the method's tree, each a JSON object of flat inputs for the main pipe in stuff wire form, such as `{"nda": {"concept": "legal.Nda", "content": {"url": "examples/mutual-nda.pdf"}}}`. Validating the method checks them: an entry naming no file of the tree, or `inputs.json`, is `method.resource_missing` with the reason `not_in_tree`, and a file that is not such a set of inputs, naming an input the main pipe lacks, a concept its input does not accept, or lacking a required input, is `method.package_invalid` with the reason `example_invalid` and its path. The main pipe they are checked against is the one a run starts at, in the domain that lists it under `[exports]`. Whether each content satisfies its input's schema is checked when the example is run. `examples` without `main_pipe` gives the reason `examples_without_main_pipe`.

The examples are offered where the method is described: `pipelex-agent inputs` adds them to its envelope as `examples` when it describes the manifest's main pipe, and the API's `POST /v1/pipe-io` lists them as `examples` beside `default_pipe_ref`.

## Exports and Visibility

The `[exports]` section controls which pipes are visible outside the package.

### Default Behavior

- **Without `METHODS.toml`, or with one that declares no `[exports]`**: every pipe of the package is visible from outside
- **With an `[exports]` section**: pipes are private by default — only the pipes listed in `[exports]` (and each bundle's `main_pipe`) are visible from outside

### Declaring Exports

Exports are grouped by domain path:

```toml
[exports.legal.contracts]
pipes = ["extract_clause", "analyze_contract"]

[exports.scoring]
pipes = ["compute_weighted_score"]
```

This manifest exports two pipes from `legal.contracts` and one pipe from `scoring`. Exports are read by domain: exporting `compute_weighted_score` from `scoring` does not export a pipe of the same name declared in another domain of the package.

### Pipes Call Their Own Package

Inside a package, a pipe calls the package's own pipes, private ones included. A sequence exported by the package can call a helper the manifest does not export, and that helper is loaded with it. A private pipe that no exported pipe calls is not loaded at all, so a problem in it never stops a consumer from loading the package.

A reference written inside a package always reaches that package's pipe. If the consumer declares a pipe with the same domain and code, or another loaded package does, the package's own call is never redirected to it.

### What a Consumer Is Refused

When a consumer references a loaded package, two mistakes are refused when the consumer loads, rather than surfacing later as an unrelated error:

- **A pipe the package does not have** is refused as an unresolved pipe dependency (`unresolved_pipe_dependency`), naming the reference and the package. The same refusal names the error when the package declares the pipe but it failed to build.
- **A pipe the package does not export** is refused as an unexported pipe dependency (`unexported_pipe_dependency`). The pipe exists, so the remedy is to call one of the package's exported pipes, or to export this one in the package's manifest.

These checks apply to the consumer's references and to a package's references to its own pipes. A package's reference to one of its own dependencies is not checked when the consumer loads, because a package's dependencies are not loaded with it.

A reference by bare code, `alias->code`, ignores the package's private pipes when it also matches an exported one, so a private helper sharing an exported pipe's code in another domain does not make the reference ambiguous.

Naming a private pipe by hand, as the pipe to run at the command line or in an API request, is not a reference from inside a method, so `[exports]` does not apply to it: a loaded private pipe can be run that way by its `alias->domain.code`.

## Cross-Package References

A bundle refers to a pipe or a concept of another package by the package's address:

```text
github.com/owner/repository/package->domain.code
```

A concept reference holds one `->` at most, and what precedes it is a package address, written with letters, digits, `.`, `_`, `-` and `/`, which may pin a tag, as in `github.com/owner/repository/package@v1.2.0->domain.Concept`. The address may also be the URL of the package's folder on GitHub, whose branch name may hold other characters. Any other text there is refused when the bundle is read. The `domain` a bundle declares is a domain of its own package, so it holds no `->`.

Example:

```toml
[pipe.analyze_item]
type = "PipeSequence"
description = "Analyze an item using another package"
steps = [
    { pipe = "github.com/acme/scoring-lib/scoring->scoring.compute_weighted_score" },
]

[concept.DetailedScore]
description = "A score computed with a detailed analysis"
refines = "github.com/acme/scoring-lib/scoring->scoring.WeightedScore"
```

A package is loaded when a pipe calls one of its pipes, when a concept refines one of its concepts (see [Cross-Package Refinement](concepts/refining-concepts.md#cross-package-refinement)), and when a field of a concept's structure holds one, through `concept_ref` or `item_concept_ref`. A pipe's `inputs` and `output` take no address: to type them by a package's concept, refine it in your bundle.

This runtime-level capability exists separately from the current public `mthds package` CLI workflow documented on this page. If you rely on cross-package references, validate them against the specific runtime setup you are using.

### Include by Address: Fetch-on-Miss

The part before `->` is the package's **full address**, so a bundle can reference a method from a public GitHub repository directly — the same reference grammar as [running a method by address](../tools/cli/run-by-address.md):

```toml
[pipe.summarize_report]
type = "PipeSequence"
description = "Extract a document then summarize it"
inputs = { doc = "PDF" }
output = "Summary"
steps = [
    { pipe = "github.com/Pipelex/methods/documents->documents.extract_page_contents_and_views", result = "pages" },
    { pipe = "summarize_pages" },
]
```

An address-based reference resolves against the **installed methods** — `~/.mthds/methods/` (global), `.mthds/methods/` in the working directory (project-local), and a `.mthds/methods/` directory beside the bundle being loaded or in a directory above it — matched by the manifest's `address` + `name`, case-insensitively. When no installed method matches, Pipelex **fetches on miss**: it fetches the package by address — honoring an `@<tag>` pin, through the same grammar, bounds, and tags-only rules as a direct fetch — installs it into `~/.mthds/methods/` (an API server installs into a store of its own, keyed by address and commit; see [Methods Configuration](../configuration/config-practical/methods-config.md#where-fetched-packages-go)), records the fetch provenance (address, tag, the commit SHA of what was actually cloned, and the manifest's `display_name`) in a `.provenance.json` sidecar beside the manifest, and loads it so resolution proceeds. The next load finds the installed copy and never touches the network again, except on an API server, which checks a pinned tag with its repository once in a while.

A few behaviors worth knowing:

- **Installed wins over a fetch, at the version the reference pins.** Once a method is installed, a reference with no `@<tag>` uses it as it is, and never sees a newer default branch: remove the installed directory to fetch it again. A reference pinning a `@<tag>` uses an installed copy only when it is that tag: a copy Pipelex fetched at that tag, as its `.provenance.json` records, or, for a copy another installer wrote without that sidecar, one whose `METHODS.toml` declares the version the tag names (`1.2.0` for `v1.2.0` or `1.2.0`). Any other installed copy refuses the bundle with an `unresolved_package_dependency` item, since `~/.mthds/methods/` holds one version of a method: remove the installed copy so that the pinned tag is fetched (with fetching disabled, install the package at that tag in its place), or have every reference to the package pin what the installed copy is, which the message names. A bundle that references a package both with and without a tag fetches the pinned tag, whose copy answers both.
- **An API server keeps each version apart.** It resolves a pinned `@<tag>` to its commit and loads that commit's own copy, so one request's fetch never changes the version another request's pin runs, and one method may call a package at two tags. A method is refused when the two versions it calls declare one concept with different fields or descriptions, since one load holds one structure for a concept and a model reads its descriptions: call the two versions from two methods. A reference with no `@<tag>` keeps the first copy fetched for such references: pin a tag to choose the version. See [Methods Configuration](../configuration/config-practical/methods-config.md#which-version-a-server-runs).
- **A fetched package is checked against the calling method's `methods.lock`.** When the method calling a package by address carries a `methods.lock` at the root of its tree, beside its `METHODS.toml`, and Pipelex resolves that package from a copy it fetched itself, whether for this load or by an earlier fetch whose copy carries a `.provenance.json` sidecar, the tree digest of that copy is compared with the digest the lock records for the package's address (matched without regard to case, any `@<tag>` stripped). A different digest refuses the load with `security.integrity_mismatch`, whose message names the address, the digest and version the lock records, and the version and digest that were fetched. The digest is compared whatever version the lock names: the version is part of the tree, in `METHODS.toml`, so a lock recording another version than the one fetched refuses the load too, and the message says to pin the reference to the locked version or to lock the method again. A bundle loaded in a later batch of the same library, such as the contents a run submits beside its library directories, is checked against the tree an earlier batch fetched and loaded for the same reference, since it runs that tree. Pipelex never fetches the locked version in place of the reference, since a lock verifies what was fetched and never chooses it. A lock that does not name the address, or no lock at all, checks nothing. A lock records one digest for each address, so a method carrying one cannot call a package at two tags whose files differ. A package shipped with the method (under `.mthds/methods/<name>/` or in a request's `dependencies`) is not checked, as it travels with the lock from the same author, and neither is a copy another installer wrote without a provenance sidecar, such as `mthds install`, which checks the lock itself. The lock is read only when a dependency the method calls resolves to a copy Pipelex fetched, for this load or an earlier one; a load whose dependencies are all shipped, or installed otherwise, never reads it. A lock Pipelex then cannot read, including one written before tree digests that records a `hash`, one whose bytes cannot be read, and one that changed since the method's tree was listed, refuses the load with `method.package_invalid`, reason `lock_invalid`, path `methods.lock`.
- **A package can travel with the method.** A method sent over HTTP to a Pipelex API server as `files` can carry the packages it calls in `dependencies`, each a map of file entries keyed by its address, and one sent as a `bundle_b64` archive under `.mthds/methods/<name>/` at its root, each with its `METHODS.toml`. The server searches them before its installed copies and before fetch-on-miss, for that request alone, so a shipped package wins over an installed copy and runs where fetching is disabled; see [Sending the method packages the method calls](../api-server/pipe-run.md#sending-the-method-packages-the-method-calls). On disk, the `.mthds/methods/<name>/` layout beside the bundle is one of the local stores above.
- **A package bundle that does not parse refuses the load.** When a bundle of a referenced package does not parse, the bundle calling it is refused with the parser's items, each naming the file as `<address>/<path inside the package>`, never by its path on the machine, whether the package was shipped with the bundle, installed or fetched.
- **A miss that cannot be bridged refuses the bundle, never a silent pass.** Fetch disabled, an address this runtime cannot fetch, or a failed fetch (a repository that does not exist, a `@tag` that is not a tag, a repository holding no package at that address) refuses the load with one `unresolved_package_dependency` item per package, with the reason and the remedy in its message. The item is located on the first reference naming the package, each bundle's pipes read before its concepts: a pipe calling it, the reference as written being in the item's `missing_pipe_code`, or a concept's `refines` or structure field, the reference being in the `concept` of the item's `params`. It is the same invalid verdict as any other mistake in the bundle: `pipelex validate` reports it, `POST /v1/validate` answers `200` with `is_valid: false`, and a run is refused with a `422` before any pipe runs. Every package of the bundle is tried before the refusal, so two bad references give two items.
- **Hosted parity warning.** A fetched method declaring Python structure classes runs locally but triggers the same warning as a direct CLI fetch: hosted execution accepts MTHDS concepts and sandboxed PipeFuncs, not in-process Python. On a sandbox-hosted deployment the fetch refuses such a package outright, with the same rule-naming error. The refusal is not specific to fetching: a sandbox-hosted deployment refuses every method whose Python declares structure classes, however it arrived (see [Python classes](concepts/python-classes.md)).

To **disable network fetches at load time**, set the switch in your `pipelex.toml` (or use the environment variable, which takes precedence):

```toml
[interpreter.methods]
fetch_on_miss = false
```

```bash
export PIPELEX_METHODS_FETCH_ON_MISS=0
```

With fetching disabled, a miss refuses the bundle with that item, whose message names the address and says to ship the package with the bundle under `.mthds/methods/<name>/` or to install it where the runtime runs (for example with `mthds install <address>`). See [Methods Configuration](../configuration/config-practical/methods-config.md).

### Example Layout

```text
your-project/
├── METHODS.toml
├── my_project/
│   ├── finance/
│   │   ├── invoices.mthds
│   │   └── invoices_struct.py
│   └── legal/
│       ├── contracts.mthds
│       └── contracts_struct.py
├── .pipelex/
│   └── pipelex.toml
└── requirements.txt
```

The `METHODS.toml` file sits at the project root. Pipelex discovers it by walking up from bundle locations until it finds the manifest, stopping at a repository's root, and the folder holding it roots the package's [method tree](method-trees.md): the files of the package its steps can read.

## Current Public CLI Workflow

The public package-management commands documented in this repo are provided by the lowercase `mthds` CLI:

```bash
mthds package init
mthds package list
mthds package validate
```

### Initialize a Manifest

```bash
mthds package init
```

This command creates `METHODS.toml` interactively. It asks for package metadata and writes a manifest with an empty `[exports]` section.

### Inspect a Manifest

```bash
mthds package list
```

This command reads the manifest from the target package directory and prints the parsed package metadata and exports.

### Validate a Manifest

```bash
mthds package validate
```

This command validates the manifest syntax and package fields.

### Target a Different Directory

All three commands accept `-C, --package-dir <path>`:

```bash
mthds package init -C ./my-package
mthds package list -C ./my-package
mthds package validate -C ./my-package
```

## Important Compatibility Note

The current public `mthds package validate` command focuses on package identity and exports. It does **not** document a public dependency-management workflow here, and it rejects a `[dependencies]` section in the current JS CLI validation path.

For this reason, this documentation only describes the stable public package-manifest workflow exposed by the current `mthds` CLI.

## Related Documentation

- [Domain](./domain.md) — How domains organize concepts and pipes
- [Libraries](./libraries.md) — How libraries load and validate bundles
- [Pipelex Bundle Specification](./pipelex-bundle-specification.md) — The `.mthds` file format
- [Package Commands](../tools/cli/pkg.md) — `mthds package` command reference
