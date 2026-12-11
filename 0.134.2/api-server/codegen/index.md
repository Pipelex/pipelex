# Resolve & Codegen

Resolve a library closure into its **normalized library crate**, and project that crate into typed artifacts (zod schemas, pydantic models, runtime structures) — over HTTP, with the same engine and the same trust chain as the local `pipelex resolve` / `pipelex codegen` commands.

Both are **Pipelex API extensions**, not MTHDS Protocol routes: they are not tagged `x-mthds-protocol` in the [OpenAPI artifact](openapi/pipelex-api.openapi.yaml), and an MTHDS runner is not required to serve them. The *crate* is a different matter — its shape is the standard's [Library Crate Format](https://mthds.ai), so the wire fields are brand-neutral and any MTHDS tool can read one. What is ours is the HTTP surface that produces it, and the type projection on top (the standard specifies none).

Both endpoints speak the [`POST /v1/validate`](pipe-validate.md) verdict discipline: a **produced verdict is always a `200`** discriminated on `is_valid`; the invalid arm carries the structured `errors[]`, one problem item per finding from pipelex's one shared builder — each item optionally carrying a [`suggested_fix`](error-responses.md#suggested-fixes). Non-2xx is reserved for *no verdict could be produced*: request-shape errors (an unknown projection `kind`/`target`, a malformed method selector) are `422` `request.invalid` RFC 9457 `application/problem+json`, a method tree that cannot be read is a `422` naming its refusal, custom Python on a deployment that is not sandbox-hosted is a `501` `pipelex.deployment.custom_code_requires_sandbox` (the refusal of Python structure classes a `422`), a registry-form `method_ref` is a `422` `request.unsupported` whose `reason` is `registry_form_method_ref`, an address-form `method_ref` that fails to resolve maps per the [`method_ref` error table](pipe-run.md#running-a-method-by-address-method_ref), auth is `401`/`403`, server faults are `5xx`.

## Selecting the method

Both endpoints take the method the way [`POST /v1/validate`](pipe-validate.md#validating-a-method-tree) and the [run routes](pipe-run.md#sending-a-method-as-a-tree) take it, as a method tree, read by the same machinery, so a tree one route accepts, refuses or resolves, the others accept, refuse or resolve the same way. The request names it with exactly one of:

- `files` (object): the method as the MTHDS protocol's map of file entries, each key a tree path and each value the file's text, `{"base64": "…"}` or `{"sha256": "…", "size": n}` naming bytes this runner already holds in its [blob store](pipe-run.md#sending-files-by-hash). The tree is written whole and loaded as the caller's library directory: every `.mthds` bundle is named by its tree path, which threads onto diagnostics and the crate's `source_map`, and every other file is one a step may read, such as a `PipeDocGen` template beside its bundle.
- `method_ref` (string): a reference to a published method. The **address form**, `github.com/<owner>/<repo>` plus an optional package selector and `@<tag>`, is resolved server-side through the same fetch path as a [`method_ref` run](pipe-run.md#running-a-method-by-address-method_ref): the package's whole tree is read from the commit and loaded as a tree sent in `files` is, and the packages it ships under its own `.mthds/methods/<name>/` are loaded beside it, so a call into one resolves. The **registry form** (any non-address reference) stays reserved: the server answers a **`422`** `request.unsupported`, whose `reason` is `registry_form_method_ref`, until method-registry resolution lands.

Providing neither or both is a request-shape `422`. Beside `files`, the request may also carry:

- `dependencies` (object): the method packages the method calls by address, each a map of file entries keyed by its address, as on a [run](pipe-run.md#sending-the-method-packages-the-method-calls). They are loaded beside the method, never merged into it, so a cross-package call resolves without the server fetching or holding a copy. `dependencies` without `files` is a request-shape `422`.
- `resources` (object): **Being retired, and refused by a later release: a file the steps read travels inside the method's tree, in `files`, at its path beside the bundle that names it.** Files the method's steps read, such as a `PipeDocGen` step's `template_file`, keyed by the path from the tree's root, each in standard base64, joining the tree with the rules and refusals of [`/v1/validate`](pipe-validate.md#sending-the-files-the-steps-read-resources). A step that names a template file the tree does not hold cannot be built, so the method is invalid. `resources` beside a `method_ref` is a request-shape `422`: a published method's files are its package's own.
- `read_scope` (string): **Pipelex-API extension.** The scope the request reads the method under, as on `/v1/validate`: a hash entry of `files` resolves in that scope's blob store, else in the caller's own id's, and only a request carrying a `read_scope` records the tree it read in the blob store; [a `jwt` caller may send only a scope under its own id](pipe-run.md#host-supplied-run-context-storage_scope-and-analytics_groups), else a `403` `auth.forbidden` whose `requirement` is `read_scope_under_caller`.
- `max_declared_item_count` (integer, optional): **Pipelex-API extension.** Raises, for this request alone, the most items the method may declare for one slot, as on a [run](pipe-run.md#declared-item-count-max_declared_item_count): the larger of it and the deployment's maximum is in force, so a lower value changes nothing, and the method loads under that maximum, so a method declaring more is refused as invalid with `pipelex.deployment.declared_count_over_limit`. It must be a JSON integer, never a boolean or a string, from 1 to the deployment's `max_declared_item_count_ceiling`, 1,000 by default; any other value is a `422` `request.invalid` naming the field.

**The tree's refusals produce no verdict**, exactly as on `/v1/validate`: a key the tree's rule refuses is a `422` `method.package_invalid` naming the rule as its `reason`, or `security.input_path_refused` for a key leaving the tree's root, a malformed entry a `422` `request.invalid`, a hash the runner does not hold a `422` `request.blobs_missing`, a tree past its limits a `422` `method.package_invalid` naming the limit, and a tree holding no `.mthds` bundle of its own a `422` `method.package_invalid` whose `reason` is `no_bundle`. A `files` member that is not a map, such as a list, is a `422` `request.invalid` naming `files`.

**Python follows the run routes' policy.** A projection runs nothing, but loading a method's library on a deployment that is not sandbox-hosted imports each of its `.py` files that declares a structure class (a `StructuredContent` subclass), which runs that file's module-level code in the server's process. So there a tree, sent or fetched, that holds any `.py` file is refused with a `501` `pipelex.deployment.custom_code_requires_sandbox` before anything is written. On a sandbox-hosted deployment, a tree whose Python declares a structure class is refused with a `422` problem, `pipelex.deployment.python_structures_refused`, as on a [run](pipe-run.md#sending-a-method-as-a-tree).

**A call by address resolves only from what was shipped.** A package the method calls by its address is loaded from the packages the request sends in `dependencies`, or that a fetched package ships under its `.mthds/methods/`, and from nowhere else: these routes never read a method installed on the runner and never fetch one. A call into a package nothing shipped is therefore the invalid verdict, one `method.dependency_missing` item per package, located on the pipe that calls it, naming the package's address as its `name` with the `reason` `not_found`. The method is written out, loaded, projected and released in a worker thread of the bounded method-load pool, so a slow load never holds up the server's other requests. A request whose client disconnects before its answer is ready has that work abandoned, a load still waiting for a thread never running, as on [`/v1/pipe-io`](pipe-io.md#a-caller-that-leaves).

## Resolve

**Endpoint:** `POST /v1/resolve`

Resolution is a first-class language operation alongside validation: the closure is merged, every ref fully qualified, refinement flattened, natives materialized, and the crate's canonical `fingerprint` computed. Resolution is **static** — it runs no dry-run sweep (runnability is `/validate`'s vocabulary), and the crate is emitted only from a library that loaded and validated.

**Request Body:**

```json
{
  "files": {
    "main.mthds": "...bundle one...",
    "steps/extract.mthds": "...bundle two...",
    "templates/invoice.docx": { "sha256": "3e9b68b71cc667168399f0bccfb64b2d16314cdc0ed78fac4819aba0dda121a0", "size": 18342 }
  }
}
```

**Response (valid verdict):**

```json
{
  "is_valid": true,
  "crate": {
    "mthds_version": "…",
    "concepts": { "…": {} },
    "pipes": { "…": {} },
    "domains": { "…": {} },
    "source_map": { "…": "main.mthds" },
    "fingerprint": "…"
  },
  "message": "MTHDS library resolved successfully"
}
```

`crate` is the canonical JSON encoding of the normalized crate — the same bytes `pipelex resolve --format json` prints, so fingerprints computed from either surface agree.

**Response (invalid verdict):** `200` with `is_valid: false` and `errors[]` (no crate exists).

## Codegen

**Endpoint:** `POST /v1/codegen`

Resolves the closure exactly like `/resolve`, then projects the crate through the two explicit axes:

- `kind` (string, required): what to project. Served: `types` (the crate's concept set as typed models). Membership follows the **trust chain** — a kind is served here exactly when its artifacts are stamped and locked, which is the promise the valid arm makes by carrying a `lock`. Input templates are user-editable scaffolds, never stamped or locked, so they cannot make that promise: a client projects one from the input form [`POST /v1/pipe-io`](pipe-io.md) serves, and `inputs` is deliberately **not** a kind here.
- `target` (string, required): for whom. `ts-zod` (zod schemas + inferred types), `python-pydantic` (self-contained pydantic models), or `python-structures` (runtime `StructuredContent` classes, for a Pipelex host).
- `pipe_ref` (string, optional): pipe selector for future per-pipe kinds — not accepted for `types` (request-shape `422`).

An unknown `kind` or `target` is a request-shape `422` problem+json, never a `200` with an error body.

**Request Body:**

```json
{
  "files": { "main.mthds": "...bundle..." },
  "kind": "types",
  "target": "ts-zod"
}
```

**Response (valid verdict):**

```json
{
  "is_valid": true,
  "kind": "types",
  "target": "ts-zod",
  "crate_fingerprint": "…",
  "engine_version": "…",
  "artifacts": [
    { "path": "types.ts", "content": "// >>> pipelex-codegen-stamp >>>\n…" }
  ],
  "lock": "# codegen.lock — generated artifact set (Pipelex codegen). Do not edit by hand.\n…",
  "lock_filename": "codegen.lock",
  "message": "Codegen artifacts generated successfully"
}
```

### Loaded and wire shapes

A run carries a large `Text`, `Markdown`, `Html` or `JSON` value as a [reference to it in storage](pipe-run.md#large-texts-arrive-as-a-reference), so `python-pydantic` and `ts-zod` emit two types for every concept reaching one: the **loaded shape** under the concept's own name, where such a value is held inline and required (`Text` is `{ text: string }`), which is what a Pipelex SDK returns once it has loaded every reference, and the **wire shape** under the name with `Wire` appended (`TextWire`, `ReportWire`), which accepts the value inline or as `url`, `size`, `mime_type` and `preview`, and is what a raw HTTP caller, or an SDK caller who opts out of loading, parses. The `ts-zod` binder carries a `parse`/`serialize` pair for both. A concept reaching no such value has one type. `python-structures` is unchanged: its classes are the runtime's own, which hold either form. See [Codegen Projections](../under-the-hood/codegen-projections.md#stored-values-the-loaded-shape-and-the-wire-shape).

### The trust chain over HTTP

Every artifact ships **stamped** (source-crate fingerprint, engine version, projection, content hash) and the response carries the matching `codegen.lock`. A client that writes each `artifacts[]` entry and the `lock` **verbatim** reproduces a local `pipelex codegen types` run byte-for-byte — so the offline `pipelex codegen check` passes on the written tree exactly as it would on locally generated files.

There is deliberately **no** server-side check route: the drift check is pure hashing over local files, offline by design.
