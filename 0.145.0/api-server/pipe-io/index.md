# Pipe I/O

Return a method's I/O artifacts — its pipe I/O contracts, its input form and its output form — without validating it.

**Endpoint:** `POST /v1/pipe-io`

The route resolves the closure through the same static core as [`POST /v1/resolve`](codegen.md#resolve), selects a pipe by the [rule](#pipe-selection) below, and derives the three artifacts with the builder that [`POST /v1/validate`](pipe-validate.md) and every run already call. It runs **no dry-run sweep**, so a call costs one load and one derivation, where `/v1/validate` mock-runs every pipe the method's main pipe reaches. A caller that shows a method, prepares its inputs or generates types for it reads this route; a caller that needs the dry-run verdict or the dry-run graph stays on `/v1/validate`, whose `views` still attach both forms beside the verdict.

It is a **Pipelex API extension**, not an MTHDS Protocol route: it is not tagged `x-mthds-protocol` in the [OpenAPI artifact](openapi/pipelex-api.openapi.yaml). The artifacts it carries are the standard's, under their neutral names — see the MTHDS specification's pages on [pipe I/O contracts, the input-form descriptor and the output-form descriptor](https://mthds.ai).

It speaks the `/v1/validate` verdict discipline: a **produced verdict is always a `200`** discriminated on `is_valid`, and a non-2xx is reserved for a request that produced no verdict.

## Request

The body names the method as the [crate routes](codegen.md#selecting-the-method) do, a method tree read exactly as [`/v1/validate`](pipe-validate.md#validating-a-method-tree) and the run routes read it, plus a pipe selector and two opt-ins:

- `files` (object) **or** `method_ref` (string), exactly one: the method, as on `/v1/resolve`. `files` is the MTHDS protocol's map of file entries, each key a tree path and each value the file's text, `{"base64": "…"}` or `{"sha256": "…", "size": n}`; `method_ref` an address-form reference to a published package, whose whole tree is fetched. Neither or both is a request-shape `422`.
- `dependencies` (object, optional): the method packages the method calls by address, each a map of file entries keyed by its address, as on a [run](pipe-run.md#sending-the-method-packages-the-method-calls). It accompanies `files` only.
- `pipe_ref` (string, optional): the qualified ref `domain.pipe_code` of the pipe to describe. Omitted, the method's entry pipe is described ([Pipe selection](#pipe-selection)).
- `all_pipes` (boolean, default `false`): describe every pipe the closure loads instead of the selected one.
- `include_files` (boolean, default `false`): echo the text of the method's own `.mthds` bundles on the valid arm.
- `resources` (object, optional): **Being retired, and refused by a later release: a file the steps read travels inside the method's tree, in `files`, at its path beside the bundle that names it.** Files the method's steps read, such as a `PipeDocGen` step's `template_file`, keyed by the path from the tree's root, each in standard base64, joining the tree as on [`/v1/validate`](pipe-validate.md#sending-the-files-the-steps-read-resources). It accompanies `files` only. A step whose template file the tree does not hold makes the method invalid.
- `read_scope` (string, optional): **Pipelex-API extension.** The scope the request reads the method under, as on `/v1/validate`: a hash entry of `files` resolves in that scope's blob store, and only a request carrying it records the tree it read there; [a `jwt` caller may send only a scope under its own id](pipe-run.md#host-supplied-run-context-storage_scope-and-analytics_groups), else a `403` `auth.forbidden` whose `requirement` is `read_scope_under_caller`.
- `max_declared_item_count` (integer, optional): **Pipelex-API extension.** Raises, for this request alone, the most items the method may declare for one slot, as on a [run](pipe-run.md#declared-item-count-max_declared_item_count): the larger of it and the deployment's maximum is in force, so a lower value changes nothing, and the method loads under that maximum, so a method declaring more is refused as invalid with `pipelex.deployment.declared_count_over_limit`. It must be a JSON integer, never a boolean or a string, from 1 to the deployment's `max_declared_item_count_ceiling`, 1,000 by default; any other value is a `422` `request.invalid` naming the field.

There is no `views` field, because the valid arm always carries all three artifacts. The hosted API also accepts a catalog `method_id`, which the platform resolves into the method's `files` before forwarding, so this server never declares it.

```json
{
  "files": {
    "METHODS.toml": "...manifest...",
    "main.mthds": "...bundle...",
    "templates/invoice.docx": { "base64": "UEsDBBQABgAIAAAAIQ..." }
  },
  "all_pipes": true,
  "include_files": true
}
```

The tree's refusals produce no verdict, as on `/v1/validate`: a `422` `method.package_invalid` naming the rule or the limit as its `reason`, `security.input_path_refused`, `request.invalid` or `request.blobs_missing`, and the custom-Python policy's refusals (see [No verdict](#no-verdict)).

## Pipe selection

A request that names a pipe in `pipe_ref` gets that pipe. A request that names none gets the method's **entry pipe**, the one a [run](pipe-run.md#sending-a-method-as-a-tree) of the same method naming no `pipe_code` starts at. The route and the run routes decide it with the same code, by the MTHDS protocol's rule, so the signature this route answers is always that of the pipe a run executes:

- **A method with a `METHODS.toml` at its tree's root**, whether the tree was fetched by `method_ref` or sent in `files`, starts at the manifest's `main_pipe`. That `main_pipe` is a bare code, and the manifest's `[exports]` say which domain's pipe it names: the pipe of that code defined by a bundle of a domain that lists it. A pipe of the same code in a domain that does not list it is never the entry pipe.
- **A method with no manifest** starts at the one `main_pipe` its bundles declare.

A manifest speaks for the whole method. When it gives no entry pipe, a `main_pipe` that a bundle declares is never read in its place, so the method has no entry pipe at all. A request that needs one, naming no pipe and not asking for `all_pipes`, is then refused as the run is, with the same code and parameters:

| Why the method has no entry pipe | `code` (`422`) | Parameters |
|---|---|---|
| It has no manifest, and no bundle declares a `main_pipe`. | `request.pipe_unspecified` | `candidates`: every pipe the method's bundles declare |
| It has no manifest, and several bundles declare a `main_pipe`, be it the same one. | `request.pipe_unspecified` | `candidates`: the `main_pipe`s they declare |
| Its manifest declares no `main_pipe`. | `request.pipe_unspecified` | `candidates`: every pipe the method's bundles declare |
| No bundle of a domain listing the manifest's `main_pipe` defines it. | `method.pipe_unresolved` | `pipe`: `main_pipe`; `missing`: the declared code; `candidates`: the pipes with the nearest names |
| Bundles of several domains listing the manifest's `main_pipe` define it. | `method.ref_ambiguous` | `ref`: the declared code; `candidates`: the pipes it matches |
| Its manifest cannot be read, or declares a `main_pipe` that no domain lists under `[exports]`. | `method.package_invalid` | `reason` and `path` |

The first codes ask the caller to name a pipe, and the `method.*` ones ask the method's author to correct the manifest. Beside a named pipe or with `all_pipes`, none of these cases but the last refuses anything: the valid arm states `default_pipe_ref: null`. A manifest that cannot be read still refuses a request with `all_pipes` that names no pipe, while a request that names its pipe in `pipe_ref` never needs the manifest, so there it only leaves `default_pipe_ref` a stated `null`.

A `pipe_ref` that selects no pipe is refused with the `422` the run routes answer for the same `pipe_code`:

- `request.pipe_not_found` for a `pipe_ref` that names no pipe of the closure, with the selection as its `pipe` parameter and the nearest pipes as its `suggestions`;
- `request.pipe_ambiguous` for a bare code that matches pipes in several domains, with the selection as its `pipe` parameter and the qualified refs to choose from as its `candidates`.

The closure is resolved first, so an invalid closure answers its invalid verdict whatever `pipe_ref` names. A selection refusal never carries the `request.invalid` of a malformed request, so a client tells the two apart by `code`.

A bare `pipe_ref` that matches one pipe (`echo` where `smoke.echo` is meant) is still resolved today, and the valid arm reports the qualified ref.

**With `all_pipes: true` the route never refuses for want of an entry pipe**, so a method that has none is still describable. The valid arm's `pipe_ref` is then the requested ref (an unknown one is still a `422`), else the method's entry pipe, else `null`.

## Response (valid verdict)

```json
{
  "is_valid": true,
  "pipe_ref": "smoke.echo",
  "pipe_io_contracts": { "smoke.echo": { "inputs": { "…": {} }, "output": { "…": {} } } },
  "input_form": { "smoke.echo": { "fields": [ { "kind": "prose", "name": "text", "…": "…" } ] } },
  "output_form": { "smoke.echo": { "field": { "kind": "prose", "name": "output", "…": "…" } } },
  "default_pipe_ref": "smoke.echo",
  "pending_signatures": [],
  "is_runnable": true,
  "files": { "main.mthds": "...bundle..." }
}
```

- `is_valid` (`true`): the closure parsed, loaded and passed static validation. It does **not** mean a dry run passed; this route runs none.
- `pipe_ref` (string | null): the qualified ref the selection resolved, read off the resolved pipe and never echoed from the request. `null` only under `all_pipes` when nothing resolves.
- `pipe_io_contracts`, `input_form`, `output_form` (objects keyed by qualified `pipe_ref`): the three artifacts, sharing one key set — the resolved `pipe_ref` alone by default, every pipe the closure loads under `all_pipes`.
- `default_pipe_ref` (string | null): the method's own entry pipe, the one a run naming no pipe starts at. A request that omits `pipe_ref` therefore always answers `pipe_ref == default_pipe_ref`. When the request named a pipe, or asked for `all_pipes`, and the method has no entry pipe, the field is a stated `null`, as it is when the request named a pipe and the root `METHODS.toml` cannot be read.
- `examples` (list of strings): the [example inputs](../building-methods/packages.md#example-inputs) the `METHODS.toml` at the tree's root lists for its `main_pipe`, each the tree path of a JSON file of flat inputs in stuff wire form, in the manifest's order. Listed only when the described pipe, `pipe_ref`, is that `main_pipe`, since the examples fill its inputs and no other pipe's. Empty when the method has no manifest or its manifest lists none, when the request named another pipe, and when the request named its pipe and the manifest cannot be read.
- `pending_signatures` (list of strings) and `is_runnable` (boolean): exactly what they mean on `/v1/validate` — the qualified refs of the pipes still declared as signatures, and `not pending_signatures`. Both come from the loaded library with no dry run, so a method whose dry run would fail is still reported runnable here.
- `files` (object, only with `include_files: true`): the text of each `.mthds` bundle of the method's own tree, keyed by its tree path. For a tree sent in `files`, it is the request's bundles, whatever entry form carried them; for a `method_ref`, the fetched package's bundles, each keyed by its path from the package root. The tree's other files and the bundles of its dependencies are never included. Without `include_files` the field is absent, not empty.

**The artifacts are pinned to `/v1/validate`.** For a closure both routes accept, each artifact map equals the same-named field of `/v1/validate`'s valid arm (requested with `views: ["input_form", "output_form"]`) restricted to the same keys: both routes derive them with the one builder and dump them the same way, keeping null members such as a contract's `item_count: null`. Both routes read the same tree, but they do not accept exactly the same methods: this route loads a package the method calls by its address only from what was shipped with it (see [Resolve & Codegen](codegen.md#selecting-the-method)), where `/v1/validate` also looks among the methods installed on the runner and fetches one on a miss; `/v1/validate` refuses a method whose dry run fails, which this route accepts, and checks the tree's Python by syntax and a `method_ref` package's `requirements.txt`, which this route does not; this route refuses a root `METHODS.toml` it cannot read when the request names no pipe, since selecting the entry pipe then reads the manifest, where `/v1/validate` still answers a verdict.

**The same maps, derived locally.** [`pipelex codegen contracts`](../under-the-hood/codegen-projections.md#the-contracts-document) writes, for a bundle on disk, what this route answers under `all_pipes: true`, the method's root `METHODS.toml` included when it is handed one method folder: the three artifact maps over every pipe the closure declares, with `default_pipe_ref`, `pending_signatures` and `is_runnable`, plus whether each pipe can run. It derives them with the same builder, with no API key and no model call, so a project can generate its contracts at build time and commit them. Unlike this route, it may read a package the bundles call by address from the methods installed on the machine, or fetch it (see [the contracts document](../under-the-hood/codegen-projections.md#the-contracts-document)).

`default_pipe_ref` names the same pipe as [`/v1/validate`'s field](pipe-validate.md#the-effective-entry-pipe) of the same name for the same method tree, since both apply the one entry rule. They differ only in how they say there is none, a stated `null` here and an absent field there. `/v1/validate` also takes inline `mthds_contents`, which this route does not, and whose default is the first `main_pipe` declared.

## Response (invalid verdict)

An invalid closure is the `200` crate verdict `/v1/resolve` gives: `is_valid: false`, the structured `errors[]` and a `message`. A call into a package nothing shipped is one, its `method.dependency_missing` item naming the package's address as its `name`. It carries no artifacts, no `pipe_ref` or `default_pipe_ref`, no runnability facts and no `files`, whatever the request asked for.

## No verdict

Every non-2xx is RFC 9457 `application/problem+json` (see [Error Responses](error-responses.md)):

- **`422`** for a malformed body or neither or both method selectors, `request.invalid` naming the field; for a tree the runner cannot read, `method.package_invalid`, `security.input_path_refused` or `request.blobs_missing`, as on [`/v1/resolve`](codegen.md#selecting-the-method); for an unreadable root manifest on a request naming no pipe, `method.package_invalid`; and for the selection refusals above, by their codes.
- **The `method_ref` fetch outcomes**, exactly as on `/v1/resolve`: `404` `method.not_found` when no package in the fetched repository matches the address, `422` for a reference that does not parse (`request.invalid`) or a package the server cannot accept (`method.ambiguous`, `method.package_invalid`), `502` `method.fetch_failed` when the fetch itself failed, and `422` `request.unsupported` for a registry-form reference.
- **The custom-Python policy of `/v1/validate` and the run routes**, whose tree the route loads: a `501` `pipelex.deployment.custom_code_requires_sandbox` for a tree holding a `.py` file on a deployment that is not sandbox-hosted, where loading the library would import each `.py` declaring a structure class and run its module-level code in the server's process, and a `422` `pipelex.deployment.python_structures_refused` for one whose Python declares a structure class.
- **`401` / `403`** for authentication, a `403` `auth.forbidden` naming `read_scope_under_caller` among them, and **`413`** `request.too_large` for a body over the size limit.
- **`500`** when an artifact cannot be derived: a pipe whose input or output JSON Schema cannot be rendered raises `PipeIOContractError`, which answers `500` as it does on `/v1/validate` — a fault of the tool, not a verdict about the method.

## A caller that leaves

The method's load waits its turn in the server's method-load pool, a few threads that every load of the process shares. When the client disconnects before the answer is ready, as a caller that gave up on a timeout does, the route abandons the work: a load still waiting for a thread is withdrawn and never runs, and a load already running finishes with its result dropped. Nothing is answered, since the connection is gone, and the server records the request once at `info` with the message `A request's work was dropped because its client disconnected`. A burst of requests whose callers gave up therefore leaves no backlog behind it. A connection that cannot report a disconnect, such as one whose body passed the server's size limit, simply lets the work run to its end. [`POST /v1/resolve` and `POST /v1/codegen`](codegen.md) behave the same way, and an abandoned code generation sends no `code_generated` usage statistic, since it neither succeeded nor failed.
