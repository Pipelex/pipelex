---
description: "Control whether Pipelex fetches address-referenced method packages from the network when they are missing from the installed methods."
---

# Methods Configuration

The `MethodsConfig` class controls the behavior of installed and fetched method packages.

## Configuration Options

```python
class MethodsConfig(ConfigModel):
    fetch_on_miss: bool
```

### Fields

- `fetch_on_miss`: When a bundle references another method by address (`github.com/...->domain.pipe` or `github.com/...->domain.Concept`) and no installed method matches, fetch the package by address and install it into `~/.mthds/methods/` so the load can proceed. The API server, which runs the methods its callers send, installs what it fetches into a store of its own instead (see [Where Fetched Packages Go](#where-fetched-packages-go)). When disabled, such a miss refuses the bundle with an `unresolved_package_dependency` item naming the address and how to ship the package with the bundle or install it, and the network is never touched at load time.

## Example Configuration

```toml
[interpreter.methods]
fetch_on_miss = true
```

## Environment Variable Override

The `PIPELEX_METHODS_FETCH_ON_MISS` environment variable overrides the config when set: `1`/`true`/`yes`/`on` enables fetching, `0`/`false`/`no`/`off` disables it. An unrecognized value is warned about and ignored in favor of the config.

```bash
# Force-disable network fetches at load time for this shell
export PIPELEX_METHODS_FETCH_ON_MISS=0
```

## Bounds on Fetching

What fetching on a miss costs is bounded, by environment variables read once when the process starts:

| Variable | Default | What it bounds |
| --- | --- | --- |
| `PIPELEX_MAX_FETCHES_PER_LOAD` | 32 | The packages one load fetches. A load that would fetch more is refused before it fetches any, with an `unresolved_package_dependency` item for each package it would have fetched. On the API server, each tag of a package counts for one. The tags one load checks with their repositories are held to the same number, counted apart: past it, the copy each tag last named is used. A tag found to have moved is then fetched at its new commit, without counting as one of the packages the load fetches. |
| `PIPELEX_LOAD_FETCH_SECONDS` | 300 | The time from one load's first fetch past which it starts no other: a package the load reaches after that is refused with its item, while a fetch under way runs to its own time limits. |
| `PIPELEX_MAX_CONCURRENT_FETCHES` | 2 | The fetches running at once in the process, whichever loads asked for them. A fetch waits for its turn within its load's time. A turn that frees goes to the waiting caller with the fewest fetches running, among equals the one given a turn the longest ago, so on a server one caller's many packages do not hold back another's. A run or a validation started from asynchronous code, as on the API server, fetches in a pool of threads of its own (except on an event loop that takes no callbacks from other threads, such as a Temporal workflow's, where the load fetches on its own thread): the load stops before its first fetch, giving back its method-load thread, and runs again once its packages are fetched. |
| `PIPELEX_MAX_FETCHED_PACKAGE_MATCH_STEPS` | 5000000 | The steps spent matching one fetched package's `.gitignore` files and `exclude` patterns each time its files are listed. A package past them is refused, naming its address. |
| `PIPELEX_FAILED_FETCH_RETRY_SECONDS` | 60 | How long a reference whose fetch failed, or whose fetched package was refused or could not be installed, is answered with that failure before it is fetched again. A tag counts as written, so another case of it is another reference. When the repository itself could not be fetched, such as when it did not answer in time, that failure also answers its other packages at the same tag, and at every tag when it could not be reached or sent nothing in time. |
| `PIPELEX_TAG_CHECK_SECONDS` | 60 | On the API server, how long the commit a pinned tag names is relied on before its repository is asked again. |
| `PIPELEX_TAG_CHECK_TIMEOUT_SECONDS` | 10 | On the API server, how long a load waits to check a tag whose copy it already holds, first for its turn to fetch, then for the repository's answer. Past it, that copy is used. Raise it when your repositories answer slowly, since a tag never checked keeps its last copy. |
| `PIPELEX_MAX_KEPT_FETCHED_PACKAGES` | 256 | The copies fetched on a miss that the store they were installed into keeps. On the API server, each version of a package is a copy. |
| `PIPELEX_MAX_KEPT_FETCHED_TOTAL_MIB` | 1024 | Their bytes together. |

After each fetch, the copies fetched on a miss are kept within the last two bounds: the least recently used leave first, and are fetched again on their next miss. Only copies this runtime fetched are counted, recognized by the `.provenance.json` their install writes, so a package installed another way, such as with `mthds install`, is never removed. A copy a library still holds for a run, or that a load used in the last minute, stays even when that leaves the store over the bound for a while.

## Where Fetched Packages Go

The command line, an MCP server you run, and a program embedding Pipelex install a package fetched on a miss into `~/.mthds/methods/<name>/`, the layout the `mthds` CLI installer writes.

The API server installs it into a store of its own, `pipelex/fetched-methods/` in its user's cache directory (`~/.cache/pipelex/fetched-methods/`, or under `$XDG_CACHE_HOME` when that names an absolute path), which it creates open to that user alone. It is kept apart from the configuration directory, which a deployment may mount read-only. Each package there has a directory of its own, named after the package and keyed by its full address and the commit that was fetched, so two packages that share a name under different addresses both install, and neither takes the other's place. The server still finds a package in `~/.mthds/methods/`, such as one installed there with `mthds install`, but never writes there. The packages a request ships with its method, under `.mthds/methods/<name>/` or in `dependencies`, are looked up first, as before.

### Which Version a Server Runs

`~/.mthds/methods/<name>/` holds one version of a method, so on a person's machine a reference pinning a `@<tag>` is refused when the installed copy is not at that tag (see [Include by Address](../../building-methods/packages.md#include-by-address-fetch-on-miss)). In the API server's own store, every version has its directory, and each reference is answered by its own copy, whatever other requests fetched:

- **A reference pinning a `@<tag>`** is resolved to the commit the tag points at, with `git ls-remote`, and loads that commit's copy, which is fetched when the store does not hold it. Two tags of one commit share its copy.
- **The tag is checked again** by the first load to call it once `PIPELEX_TAG_CHECK_SECONDS` have passed since the last check. A tag that moved then runs its new commit, and one that was deleted is refused.
- **When the repository cannot be reached**, does not answer within `PIPELEX_TAG_CHECK_TIMEOUT_SECONDS`, or the load has no time left to fetch, the copy the tag named at its last check is used, with a warning in the log, and the tag is checked again later. A tag the store holds no copy for is refused. With fetching disabled, a tag is never checked, and the copy held for it is used.
- **A reference with no tag** keeps the first copy fetched for such references, for as long as the store holds it. A copy fetched for a pinned reference never answers it. Pin a tag to choose the version.

A copy installed in `~/.mthds/methods/` answers first, for a reference with no tag and for one pinning the tag that copy is at.

The versions kept are bounded with every other copy, by `PIPELEX_MAX_KEPT_FETCHED_PACKAGES` and `PIPELEX_MAX_KEPT_FETCHED_TOTAL_MIB`. The store also keeps a small record of the copy each reference runs, in `.references/`, which leaves with that copy. The records of tags are also held to four for each copy the store may keep, the oldest leaving first; a tag whose record left is resolved again.

## Private Repositories

Every git command a fetch runs, on a miss as for a `method_ref` on the API server or `pipelex run` by address at the command line, runs isolated from the git setup of the user it runs as: it reads no system or global git configuration and no `GIT_*` variable, asks no credential helper or askpass program, reads no `~/.netrc` and never prompts. A fetch therefore reaches public repositories alone, unless `PIPELEX_METHOD_FETCH_TOKENS` names a token for the repository's GitHub owner: a JSON object mapping an owner, a user or an organization, to the token sent to that owner's repositories and to nothing else, such as `{"acme": "github_pat_..."}`. Owners are matched without regard to case. On the API server, every caller can then run the methods of the repositories the token can read, so name only owners whose methods all its callers may run. The token travels in the git command's environment, never its arguments, and no message names it.

## Python in a Fetched Package

On the API server, where PipeFunc runs in the server's own process (the `direct` execution mode), a package fetched on a miss, or for an earlier request, that holds any `.py` file is refused when the method loads, before any of its bundles is read, with a `501` `pipelex.deployment.custom_code_requires_sandbox` whose `origin` is `package`, as a method sending Python is. A sandbox-hosted server loads it and runs its Python in the sandbox. The command line, an MCP server you run, and a program embedding Pipelex load the packages their user named, Python included.

## When to Disable It

- Offline or air-gapped environments, where a fetch could only hang or fail.
- Deployments that must never pull code from the network at load time.
- Reproducibility-sensitive runs where every dependency must be pre-installed and reviewed.

## Related Documentation

- [Packages](../../building-methods/packages.md) — Cross-package references and include by address
- [Run a Method by Address](../../tools/cli/run-by-address.md) — The reference grammar, bounds, and provenance
