---
description: "Run, validate, and build against a method fetched straight from a public GitHub repository, addressed as github.com/owner/repo[/name][@tag]."
---

# Run a Method by Address

Every command that takes an installed method name — `pipelex run method`, `pipelex validate method`, the `pipelex build` method commands, and their agent-CLI twins — also accepts a **method reference**: a globally resolvable address pointing at a package in a public GitHub repository. Pipelex fetches the repository, locates the package inside it, and runs it, with no install step.

```bash
# Run a method from the public library at a pinned tag
pipelex run method github.com/Pipelex/methods/documents@v0.1.0 --inputs inputs.json

# Same method, default branch at HEAD (no tag)
pipelex run method github.com/Pipelex/methods/documents --pipe extract_document_text

# Validate a method by address
pipelex validate method github.com/Pipelex/methods/documents --pipe extract_document_text
```

## The reference grammar

A method reference is `<address>[@<tag>]`:

- **The address** is `github.com/<owner>/<repo>[/<selector>]` (GitHub only for now). The first two path segments name the repository — the clone URL is derived as `https://github.com/<owner>/<repo>.git` — and anything after them selects a package *within* the repository.
- **A bare address** (no `@<tag>`) means the repository's default branch at HEAD.
- **`@<tag>`** pins the repository at that git tag. The recommended form is `vX.Y.Z` (e.g. `@v0.2.0`). The name must be a tag — a branch name after `@` is refused, so only tags pin a revision.

Full browser URLs keep working: `https://github.com/owner/repo` (with or without `.git`) is normalized into the address form, and a `/tree/<branch>/...` deep link is accepted with the branch segment discarded — only tags pin a revision.

Every fetch prints its provenance — the resolved package address, the tag when one was named, and the **commit SHA of what was actually cloned**. Tags can move; the SHA is what makes a run reproducible and explainable.

## How the package is located: manifest identity

The package inside the repository is located by **manifest identity, not directory path**. Pipelex reads the `METHODS.toml` files of the commit it cloned and selects the one whose identity matches the requested address:

- A **repo-root package** matches when its manifest `address` equals the requested address.
- A **package in a library repo** matches when its manifest `address + "/" + name` equals the requested address. For example, in [`Pipelex/methods`](https://github.com/Pipelex/methods) the documents package's manifest carries `address = "github.com/Pipelex/methods"` and `name = "documents"`, so its full address is `github.com/Pipelex/methods/documents` — wherever it sits in the repository tree.

Address comparison is case-insensitive, matching GitHub's own behavior for owner and repository names.

No match, or more than one, is a loud error listing the packages the clone does contain — so requesting a library repo's bare address tells you which packages it offers.

## The entry pipe

The pipe to run defaults to the manifest's `main_pipe`; `--pipe <code>` overrides it. A method with no `main_pipe` requires `--pipe`.

## Where outputs land

The fetched clone is temporary: it lives in a system temp directory and is deleted when the CLI process exits. Default outputs therefore anchor in **your current working directory** — `pipelex run method <ref>` writes into `./results/`, and the `pipelex build` method commands write their generated files there too, so nothing you produced disappears with the clone. An explicit `--output-dir` / `--output` is honored verbatim. For an installed method or a local path, defaults stay inside the method's own directory, as before.

## Running by address on the hosted API

With `--hosted` (or `[run] execution = "hosted"`), `pipelex run method <ref>` fetches nothing: the address goes to the hosted Pipelex API as a method reference, and the hosted runner locates and fetches the package itself, under the same grammar and the same manifest-identity rule. The entry pipe is still the manifest's `main_pipe` unless `--pipe` names another, outputs still land in `./results/` under your working directory, and a relative `--inputs` path resolves against the working directory, since there is no local clone to anchor it to. `-L` is refused, because the hosted API loads no local library alongside an address. See [Running on the Hosted API](run.md#running-on-the-hosted-api).

```bash
pipelex run method github.com/Pipelex/methods/text_stats@v0.2.0 --hosted --inputs '{"text": "Hello world."}'
```

!!! warning "A fetched method runs on your machine"
    Without `--hosted`, the package's Python runs in Pipelex's own process, with your permissions. `pipelex validate method` and the `pipelex build` method commands already import its files, which runs their top-level code, and a run also calls its PipeFunc functions. Read the repository first, and pin a tag. The commit SHA Pipelex prints says exactly what was fetched. See [Methods You Did Not Write](../../configuration/project-trust.md#methods-you-did-not-write).

## Python in fetched methods: the hosted rule

What decides whether Python in a method is acceptable is **where it would execute**:

- `.mthds` content is data — always fine.
- **PipeFunc `.py`** is supported: on hosted deployments it executes in a network-blocked sandbox, never in the runner's process. This holds for a package the hosted runner fetches by its address; a local bundle sent with `--hosted` carries only its `.mthds` files, so its PipeFuncs stay behind (see [Running on the Hosted API](run.md#running-on-the-hosted-api)).
- **Python structure classes** (`StructuredContent` subclasses) would have to be imported into the runner's own process to back a concept, so *hosted execution accepts MTHDS concepts and sandboxed PipeFuncs, not in-process Python*. A fetched method declaring structure classes runs locally, but the CLI prints a hosted-parity warning with the route: declare the types as MTHDS concepts with inline structures, and have a PipeFunc import the classes the sandbox generates from them (`from structures import <domain>__<Concept>`). The module `pipelex build structures` writes is accepted as long as it is left as generated.

## Bounds

Only the files of the package you name are written to your disk. When the repository's host can leave files out, as GitHub does, only they and the repository's `METHODS.toml` files, which locate the package, are downloaded. They are written byte for byte as the commit stores them, whatever a `.gitattributes` says, and a git submodule inside the package is left out. The clone needs git 2.29 or later. Fetched packages are bounded: the fetch has a fixed timeout, and the selected package is capped in file count, checked before its files are downloaded, and in total bytes, checked before they are written (tunable via the `PIPELEX_MAX_FETCHED_PACKAGE_FILES` and `PIPELEX_MAX_FETCHED_PACKAGE_TOTAL_KIB` environment variables). The manifest scan that locates the package is bounded too: at most `PIPELEX_MAX_SCANNED_MANIFESTS` manifests are considered per repository, and each `METHODS.toml` is read only if it is a regular file. A `METHODS.toml` that is a symlink, or is not a regular file, is skipped and reported without ever being opened, so a repository cannot make the scan read a file of your machine. No more than `PIPELEX_MAX_MANIFEST_FILE_KIB` of one is read, and a manifest over that ceiling, or not valid UTF-8, is skipped and reported too. The package you run is then listed under your machine's own limits, as a local folder is, and a package it calls by address under a smaller number of match steps (see [Limits and the tree digest](../../building-methods/method-trees.md#limits-and-the-tree-digest)). Content exceeding the caps is rejected with a clear error. Symlinks are refused outright: a fetched package containing one (file or directory) is rejected, because a link's target would bypass the content scans.

## Referencing a Method by Address from Your Own Method

The same addresses work *inside* a bundle: a pipe step can reference another method's pipe as `github.com/...->domain.pipe_code`, a concept can refine or hold another method's concept as `github.com/...->domain.Concept`, and a reference that misses the installed methods is fetched and installed automatically (fetch-on-miss). A reference pinning a `@<tag>` is refused when the installed copy is another version. See [Packages → Include by Address](../../building-methods/packages.md#include-by-address-fetch-on-miss).

## Related Documentation

- [CLI Run](run.md)
- [CLI Validate](validate.md)
- [Methods & Packages](../../building-methods/packages.md)
- [Methods Configuration](../../configuration/config-practical/methods-config.md)
