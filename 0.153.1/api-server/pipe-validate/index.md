# Pipe Validate

Validate a method by parsing, loading, and dry-running its pipes without executing them. When a value of the method names a file rather than holding its text, the step that reads it is judged on a stand-in text ([Values That Name a File](../features/validation-dry-run.md#values-that-name-a-file)).

**Endpoint:** `POST /v1/validate`

`/validate` is a **diagnostic endpoint**: any verdict the validator can produce — valid, invalid, or valid-but-not-runnable — rides an HTTP **200**, discriminated in the body on `is_valid`. "Invalid, here are the problems" is the *successful product* of the call, not a transport failure. Non-2xx is reserved for the cases where **no verdict could be produced** (a malformed request body, an `mthds_sources` length mismatch, a method tree that cannot be read, a `method_ref` that could not be resolved, auth, or a server fault).

**Request Body:**

```json
{
  "files": {
    "my_domain.mthds": "domain = \"my_domain\"\ndescription = \"My domain\"\nmain_pipe = \"my_pipe\"\n\n[concept.MyResult]\ndescription = \"A result\"\n\n[pipe.my_pipe]\ntype = \"PipeLLM\"\ndescription = \"Process input\"\ninputs = { text = \"native.Text\" }\noutput = \"MyResult\""
  }
}
```

The method to validate is sent in `files`, a map from each file's path in the method's folder to that file's content, exactly as a run sends it, or named by its address in `method_ref`. The older `mthds_contents`, an array of `.mthds` texts, is still accepted, but it is being retired together with `mthds_sources` and `resources`, which serve it, and a later release refuses them.

**Request Fields:**

- `files` (object, optional): The method as a map of file entries, the MTHDS standard's method tree, each value the file's text, `{"base64": "…"}` or `{"sha256": "…", "size": n}`, read as on a run — see [Validating a method tree](#validating-a-method-tree). Exactly one of `files` / `method_ref` / `mthds_contents` must be provided
- `dependencies` (object, optional): **Pipelex-API extension.** The method packages the method calls by address that the runner cannot fetch, each a map of file entries keyed by its address, as on a [run](pipe-run.md#sending-the-method-packages-the-method-calls). Accompanies `files`
- `method_ref` (string, optional): **Pipelex-API extension.** Validate a published method by address — `github.com/<owner>/<repo>` plus an optional package selector and `@<tag>` — resolved by this server through the same fetch path as a [`method_ref` run](pipe-run.md#running-a-method-by-address-method_ref): the repository is fetched at the tag, the package located by manifest identity, and its tree read from the commit's git objects and validated as a tree sent in `files` is — see [Validating a method tree](#validating-a-method-tree). Exactly one of `files` / `method_ref` / `mthds_contents`; `mthds_sources` cannot accompany it. A package holding Python and a `requirements.txt` has its requirements checked on this server against the packages the deployment's PipeFunc sandbox offers for them before anything is validated, and a requirement the sandbox does not meet, or a line the standard refuses, makes the verdict `is_valid: false` with one item per line, whose `source` is `requirements.txt` and whose `line` is the line's number; a deployment refusing the requirements with its own explanation, no environment it can build holding them, makes it `is_valid: false` with one item on `requirements.txt` and no line
- `mthds_contents` (list[str], optional): **Being retired: send the method in `files`.** MTHDS contents to validate (always an array, even for a single file). Exactly one of `files` / `method_ref` / `mthds_contents` must be provided. Still accepted until a later release refuses it. At most `MAX_MTHDS_FILES_PER_REQUEST` files (128 by default, as on the run routes), each of at most `MAX_MTHDS_FILE_KIB` (1 MiB by default); past either is a `422` `request.invalid` naming `mthds_contents`.
- `read_scope` (string, optional): **Pipelex-API extension.** The scope the validation reads the method under, as a run's `read_scope`, which a multi-tenant host sends for the organization it serves; [a `jwt` caller may send only a scope under its own id](pipe-run.md#host-supplied-run-context-storage_scope-and-analytics_groups), else a `403` `auth.forbidden` whose `requirement` is `read_scope_under_caller`. A hash entry of `files` resolves in that scope's blob store — see [Sending files by hash](pipe-run.md#sending-files-by-hash) — and the runner hands the scope to its validator, so a validation dispatched to a worker can hand it the method through that store — see [Where validation runs](#where-validation-runs). Omitted, a hash entry resolves in the caller's own id's store, but only a validation carrying it records the tree it read in the blob store, and the validator is handed no scope, so a dry run without one leaves nothing stored
- `max_declared_item_count` (integer, optional): **Pipelex-API extension.** Raises, for this validation alone, the most items the method may declare for one slot, an input or an output written `Concept[N]` or a controller step's `nb_output`: the larger of it and the deployment's maximum is in force, so a lower value changes nothing. The validation loads the method under that maximum, so a method declaring more is the invalid verdict `pipelex.deployment.declared_count_over_limit`, and a validation dispatched to a worker hands the worker the same maximum — see [Declared item count](pipe-run.md#declared-item-count-max_declared_item_count). It must be a JSON integer, never a boolean or a string, from 1 to the deployment's `max_declared_item_count_ceiling`, 1,000 by default; any other value is a `422` `request.invalid` naming the field.
- `allow_signatures` (boolean, optional, default `false`): controls only the **sweep mechanics** for `PipeSignature` placeholders — whether signature pipes are mock-run during the dry-run sweep and therefore listed in `validated_pipes`. It does **not** change the verdict: an unimplemented signature is never a rejection, it is a *runnability fact* reported via `pending_signatures` + `is_runnable` in both modes
- `mthds_sources` (list[str] | null, optional): **Being retired with `mthds_contents`: the files of a method sent in `files` are named by their tree paths.** Per-file sources, parallel to `mthds_contents` — see [Sourcing submitted files](#sourcing-submitted-files). When present it must match `mthds_contents` in length (a mismatch is a 422 request error), and it accompanies `mthds_contents` alone, since a tree's files are named by their tree paths
- `resources` (object | null, optional): **Pipelex-API extension, being retired with `mthds_contents`: put the files in the method's tree, in `files`.** The files the bundle's steps read, such as a `PipeDocGen` step's `template_file`, as a map from the path the step names to the file's bytes in standard base64 — see [Sending the files the steps read](#sending-the-files-the-steps-read-resources). It accompanies `mthds_contents` or `files`, whose tree each file joins; beside `method_ref` it is a 422
- `render` (list[str], optional, default `[]`): opt-in *rendered text* to attach to the verdict — see [Opt-in extras](#opt-in-extras-render-and-views)
- `views` (list[str], optional, default `[]`): opt-in *structured views* to attach to the verdict — see [Opt-in extras](#opt-in-extras-render-and-views)
- `orchestration_mode` (string | null, optional): per-request backend override for the validation dispatch — see [Where validation runs](#where-validation-runs). Honored only when the deployment allows it; a forbidden override is a 422 `pipelex.deployment.orchestration_override_forbidden`
- `analytics_groups` (object | null, optional): **Pipelex-API extension.** The groups the caller belongs to, as a mapping of group type to group key, with the same rules as on a run — see [Who the validation is done for](#who-the-validation-is-done-for). A mapping outside those rules is a 422 `request.invalid` naming the field `analytics_groups`

**Response (the verdict union):**

The 200 body is one of two arms, discriminated on the mandatory `is_valid` field. A consumer pattern-matches `is_valid` to learn the verdict — it never inspects a status code or catches an exception body.

**Valid arm (`is_valid: true`)** — the canonical Pipelex validation report (the exact same artifact shapes `PipelexMTHDSProtocol.validate` returns when the runtime is used locally) plus this server's wire-only extras (`mthds_contents` echo, `message`, `default_pipe_ref`):

```json
{
  "is_valid": true,
  "bundle_blueprint": {
    "domain": "my_domain",
    "description": "My domain",
    "main_pipe": "my_pipe",
    "concept": { "...": "..." },
    "pipe": { "...": "..." }
  },
  "pipe_io_contracts": {
    "my_domain.my_pipe": {
      "inputs": { "text": { "concept_ref": "native.Text", "presence": "plain", "multiplicity": "single", "item_count": null, "json_schema": { "...": "..." } } },
      "output": { "concept_ref": "my_domain.MyResult", "multiplicity": "single", "item_count": null, "optional": false, "json_schema": { "...": "..." } }
    }
  },
  "graph_spec": { "...": "..." },
  "validated_pipes": [
    { "pipe_ref": "my_domain.my_pipe", "status": "SUCCESS" }
  ],
  "pending_signatures": [],
  "is_runnable": true,
  "tree_files_read": {
    "my_domain.my_pipe": []
  },
  "tree_file_readers": {},
  "mthds_contents": ["..."],
  "message": "MTHDS content validated successfully",
  "default_pipe_ref": "my_domain.my_pipe"
}
```

**Response Fields (canonical report — valid arm):**

- `is_valid` (`true`): the discriminant of the valid arm — always `true` on this report
- `bundle_blueprint` (object): the batch's primary blueprint — the first file declaring `main_pipe`, else the first file
- `pipe_io_contracts` (object): per-pipe input/output contracts, keyed by the namespaced `pipe_ref` (`domain.code`). Each input carries its `concept_ref`, `presence`, `multiplicity` (`single` | `variable` | `fixed`), `item_count` and the JSON Schema of its content; the output carries its fully qualified `concept_ref`, `multiplicity`, `item_count`, `optional` and the JSON Schema of its payload. `item_count` is the exact count on `fixed`, always greater than one since `Concept[1]` reads as `single`, and `null` otherwise, so an output declared `Text[3]` reports `"multiplicity": "fixed", "item_count": 3`
- `graph_spec` (object, optional): best-effort execution graph of the pipe a selector-less run of this request would execute — the pipe [`default_pipe_ref`](#the-effective-entry-pipe) names — dry-run against the validated library; absent when no entry pipe is determined or the graph dry-run degrades
- `validated_pipes` (list): per-pipe sweep outcomes — `{pipe_ref, status}` entries with status `SUCCESS` | `FAILURE` | `SKIPPED`. A pipe neither the main pipe nor a pipe the method's `METHODS.toml` exports runs reads `SKIPPED`, with a `pipelex.validation.unused_pipe` warning (see [What the sweep dry-runs](#what-the-sweep-dry-runs))
- `warnings` (list): advisory findings that never flip `is_valid`, each a problem item with the same shape as an item of the invalid arm's `errors`, so one parser reads both. Six families, always in this order: the useless-`!` lint (`method.optional_force_redundant`), the entry-pipe vacuous-presence lint (`method.input_presence_vacuous`), the intent-hint lints (`method.hint_invalid`, whose `reason` is `unknown_key`, `unknown_intent`, `inapplicable_intent`, `unknown_role`, `inapplicable_role`, `unknown_part`, `inapplicable_part` or `duplicate_part`, whose `hint` names the hint, and whose `location` names the declaration the hint is on: `field` `concept.<Concept>` for a concept, `concept.<Concept>.structure.<field>` for a field of its structure, `pipe` and `input` for a pipe's input), the dubious plain choice options (`method.choice_option_dubious`, an empty or repeated option of a plain `choices` list, whose `reason` says which), the warnings a `PipeDocGen` step's template check found in its office template file during the dry run (`pipelex.docgen.template_warning`, whose `template` names the file and `finding` says what the check found, located at the step by its `pipe`), and the pipes neither the main pipe nor an exported pipe runs (`pipelex.validation.unused_pipe`, located at the pipe by its `pipe`), these last two in the order of `validated_pipes`. A member an item does not have is absent, never `null`. Empty when there is nothing to report
- `pending_signatures` (list[str]): namespaced refs of pipes still declared as signatures (contract-only pipes — `inputs`/`output` with no `type` and no implementation) in the assembled library — what remains to implement
- `is_runnable` (boolean): `pending_signatures` is empty — whether the validated library is complete enough to run
- `tree_files_read` (object): per step, the files of the method's tree it reads, keyed by the same namespaced `pipe_ref` as `pipe_io_contracts`. Each entry is a list of `{tree_path, use}` items, `tree_path` being the file's path from the root of the method's tree with forward slashes, never a path on the server, and `use` one of `template` (a `PipeDocGen` step's `template_file`), `template_asset` (a file an HTML template names by a literal relative URL, such as an image, a stylesheet or a font, or a file a stylesheet it names refers to) and `python_module` (the module holding a `PipeFunc` step's function, `module.py` or a package's `__init__.py`). A step that reads no file, a controller or a step whose template is written inline with no asset, has an empty list, and so does a `PipeFunc` whose function is found on the runtime's import path rather than in the tree. See [Validating a method tree](#validating-a-method-tree)
- `tree_file_readers` (object): the same facts read the other way, keyed by tree path in sorted order, each listing the `pipe_ref`s of the steps that read that file. A file of the tree that no step reads, the bundles themselves, a README or a package's `__init__.py` beside its modules, has no entry

**Response Fields (wire extras, valid arm only, this server only):**

- `mthds_contents` (list[str]): the text of the validated bundles: the `.mthds` files of a method sent in `files` or fetched by `method_ref`, in tree path order, or the request's own `mthds_contents`
- `message` (string): status message
- `default_pipe_ref` (string, optional): the qualified `domain.pipe_code` a caller gets by **omitting** the pipe selector — the pipe a selector-less run of this same request would execute; absent when no entry pipe is determined. See [The effective entry pipe](#the-effective-entry-pipe) below

A top-level member the verdict has no value for is **absent** from the body, never written as `null`.

**Response Fields (opt-in, present only when requested):**

- `input_form` (object, valid arm only, requires `views: ["input_form"]`): per-pipe input-form descriptors, keyed by the same namespaced `pipe_ref` as `pipe_io_contracts`. Each entry carries an ordered `fields` list describing what a caller must collect to run that pipe — a field's `kind` (drawn from a closed vocabulary), its `name`, whether it is `required`, whether an empty value should `gate` the run, and the per-kind detail (`choices`, `item_count`, `default_value`, nested `concept_ref`, …). It is a **projection of facts the verdict already states**, derived from what the bundle authored rather than from the emitted JSON Schema, so a client can render a run form from the verdict alone
- `output_form` (object, valid arm only, requires `views: ["output_form"]`): per-pipe output-form descriptors, keyed by the same namespaced `pipe_ref` as `pipe_io_contracts`. Each entry carries a single `field`, drawn from the same closed field vocabulary `input_form` uses, describing what that pipe produces — so a caller rendering a result, or registering a tool signature with a return type, reads the output's shape without inferring it from a value. Its JSON Schema is not here: that rides `pipe_io_contracts[…].output.json_schema`, and the pairing is the point — the descriptor states what the output IS, the schema names the property its payload arrives under
- `rendered_markdown` (string, both arms, requires `render: ["markdown"]`): a server-rendered Markdown view of the verdict. The valid arm's is produced by the renderer the local CLI uses; the invalid arm's presents the very items `errors` holds, in the same view, each numbered under its code's title with its code, where it is, its sentence, its suggestions and its suggested fix, so it never says what that view of the items leaves out

**Invalid arm (`is_valid: false`)** — the per-error diagnostics plus the runnability facts; the structural artifacts (`bundle_blueprint`, `pipe_io_contracts`, `graph_spec`, `validated_pipes`) and `mthds_contents` are **absent**, because they do not exist when load/parse/wiring failed:

```json
{
  "is_valid": false,
  "errors": [
    {
      "code": "method.identifier_invalid",
      "detail": "A name is not a valid identifier",
      "location": { "file": "broken.mthds" }
    }
  ],
  "pending_signatures": [],
  "is_runnable": false,
  "message": "The method does not validate."
}
```

**Response Fields (invalid arm):**

- `is_valid` (`false`): the discriminant of the invalid arm
- `errors` (list): the structured per-error diagnostics a client maps to per-line problems, each a problem item — built by pipelex's one shared builder, so they are the same findings the agent CLI reports. Each item carries the registry `code` a program branches on, the `detail` its code renders from the item's `params`, and the `location` the runtime can attribute (`pipe`, `concept`, `field`, `file`, `line`, `column`). A member an item does not have is absent, never `null`. An item may also carry a **`suggested_fix`** — a structured, deterministic repair (`fix_code`, `description`, `safety: safe|unsafe`, the `file` to apply it to, and the `ops[]` of semantic TOML patch operations to apply). It is present only when the fix planner derived one from the typed error data; a client that ignores it behaves exactly as before. See [Error Responses → Structured validation errors](error-responses.md#structured-validation-errors) and [→ Suggested fixes](error-responses.md#suggested-fixes) for every field. The array is **never empty on an invalid verdict** (the structured-info invariant is total): a failing dry run becomes one item per failing pipe, under the failure's own code, located at the innermost pipe that failed (its `pipe` and, when known, its `file`), a TOML syntax error is a `method.syntax` item carrying the `line` and `column` the parser stopped at, and a parse-level failure with no attributable locator (an empty blueprint, an elaborator failure) becomes one residual item under the code of the refusal. Every refusal of the bundle while it loads is an item of the verdict, never a no-verdict `5xx`: an unknown model is a `model.unknown` item on the pipe's `model` field, naming the `model` and its `model_type` (a reference the deck does not define, or a bare handle it serves only as another model type, such as an LLM named in a `PipeImgGen`; [`GET /v1/models/check`](models.md#check-a-model-reference) answers the same question for one reference), a model setting the model it resolves to refuses (a reasoning setting on a model that does not reason, for instance) is a `model.capability_unsupported` item on the field naming the setting, a `PipeFunc` step whose function its method's files do not hold, or do not define as a top-level function marked `@pipe_func()`, is a `method.function_invalid` item on its `function_name` field, and a call into a method package this runtime cannot resolve (not installed and not fetchable, or a fetch that failed) is a `method.dependency_missing` item on the first pipe naming the package, whose `name` is the package as the reference names it
- `pending_signatures` (list[str]): best-effort outstanding signatures (empty on the invalid arm, since no library was assembled)
- `is_runnable` (`false`): an invalid bundle is never runnable
- `message` (string): the human-readable verdict summary, the sentence the refusal's code renders

## What This Endpoint Does

The route wraps the runtime's protocol `validate`: parse → load → dry-run the entry pipe, drawing its graph, then every other pipe it reaches → build the per-pipe IO contracts → assemble the canonical report. The runner returns the verdict as a value — the canonical report on the valid arm, or a `BundleValidationFailure` (the refusal's problem with its validation items, a bundle the caller can fix) on the invalid arm — and the route maps the invalid verdict to the 200 invalid arm by matching the returned value, never by catching a transport error. A bundle that declares no `main_pipe`, when no manifest names one either, validates normally and simply carries no `graph_spec` — there is no main-pipe precondition.

### What the sweep dry-runs

The sweep validates the method from its entry pipe, the pipe [`default_pipe_ref`](#the-effective-entry-pipe) names, or for `mthds_contents` the one `main_pipe` its bundles declare; `mthds_contents` whose bundles declare several distinct `main_pipe`s are several methods, validated like a library, every pipe a root, so the verdict never depends on the order of the bundles:

- **The entry pipe runs first, and draws the graph.** Its dry run is traced, so the one run gives both its verdict and `graph_spec`, and the entry pipe is dry-run once, failing or not. The one failure only tracing meets, the values its graph records repeating past the run's limits, does not count against the method: that run alone is run again untraced, which decides the entry pipe's verdict, and the validation then carries no `graph_spec`. It runs every pipe it reaches, as a real run would, each outcome of a condition and each branch of a batch included, since the graph has a node for each. Inside that run nothing is reused: a pipe the tree runs in two places, even on the same inputs, runs in both, once per node of the graph. **The entry pipe's run proves every pipe it runs successfully**: such a pipe reads `SUCCESS` in `validated_pipes`, with the warnings its runs found, and is never dry-run again as its own root, whatever inputs its own dry run would mock, since the entry pipe ran it on the values the method itself gives it.
- **The pipes a method's `METHODS.toml` exports are entry points too.** An exported pipe is the method's public surface, which other methods run, so each one the entry pipe does not reach is dry-run next as its own root, callers first, and a failure in it is located as any other. Its run proves the pipes it runs successfully, as the entry pipe's does. Every bundle's own `main_pipe` is such an entry point too. This applies to a method tree, sent in `files` or fetched by `method_ref`; `mthds_contents` carry no manifest.
- **Only the pipes the entry points reach are validated.** A pipe neither the entry pipe nor an exported pipe runs, directly or through the pipes they run, is not dry-run: it reads `SKIPPED` in `validated_pipes` and gets the advisory warning `pipelex.validation.unused_pipe`. It never flips `is_valid`.
- **The roots are only the pipes no entry point's run proved.** A pipe an entry point reaches but whose run never succeeded there, such as a step after one that failed, is dry-run as its own root, unless a run with its input signature already succeeded. Its own dry run is skipped when a run of the same pipe already succeeded in this validation on inputs of the same concepts, multiplicity, list lengths, those of lists nested in a structured input included, and presence, with the same run settings, such as the run the entry pipe made of it: it then reads that run's verdict and reports that run's warnings again. A run that failed is never reused, so a failure is always located and worded as its own dry run finds it.
- **A method with no entry pipe validates every pipe as a root**, callers first, with the same reuse, and carries no `graph_spec`.

The verdict, the located failures and the warnings of every reached pipe are those the previous sweep, which dry-ran each pipe on its own, gave, with one difference: a failure that sweep met only in the own dry run of a pipe the entry pipe ran successfully, on mocked inputs the method never gives it, such as a mocked list shorter than the one the method passes, is not met any more.

## The effective entry pipe

`default_pipe_ref` names the pipe a run of this same request would start at if the caller named none. What decides it depends on how the request carries the method:

- **A method tree**, sent in `files` or fetched by `method_ref`, follows the MTHDS protocol's entry rule, the one the [run routes](pipe-run.md#sending-a-method-as-a-tree) and [`/v1/pipe-io`](pipe-io.md#pipe-selection) apply. With a `METHODS.toml` at its root, the method starts at the manifest's `main_pipe`, the pipe of that code in a domain that lists it under `[exports]`. With no manifest, it starts at the one `main_pipe` its bundles declare.
- **Inline `mthds_contents`** hold no manifest and keep the caller's order, so the run starts at the first `main_pipe` declared in the list, even when several contents declare one.

The field is absent when the method has no entry pipe. For inline contents, that is when none of them declares a `main_pipe`. For a method tree, it is when its manifest declares no `main_pipe`, or one that gives no single pipe in the domains listing it, or cannot be read, or when it has no manifest and its bundles declare no `main_pipe`, or several. A bundle's own `main_pipe` is never read in place of the manifest's. A run naming no pipe is then refused, and [Pipe selection](pipe-io.md#pipe-selection) gives the code of each case. The method itself still validates.

The field exists because the canonical report is **manifest-blind**: `bundle_blueprint` is the batch's primary blueprint, so for a package whose `METHODS.toml` entry differs from — or exists without — a bundle-level `main_pipe`, a consumer deriving the entry pipe from `bundle_blueprint.main_pipe` alone gets the wrong pipe, or none. Reading `default_pipe_ref` is how a client projects an entry signature that matches what [`POST /v1/execute`](pipe-run.md#running-a-method-by-address-method_ref) and `POST /v1/start` actually default to.

The graph is drawn from the same pipe: the route hands a method tree's entry pipe to the runtime as the graph target, so `graph_spec` draws the pipe `default_pipe_ref` names, including for a package whose bundles declare no `main_pipe` at all, whose entry pipe only the manifest states. A tree with no entry pipe carries neither field. The target travels with the dispatch, so a validation sent to a worker is graphed the same way.

The field rides the valid arm only. The invalid arm assembles no library, so there is no entry pipe to name and the field is absent, like the other structural artifacts.

## Opt-in extras (`render` and `views`)

A caller that wants the artifacts without the verdict — to show a method, prepare its inputs or generate types for it — reads [`POST /v1/pipe-io`](pipe-io.md) instead: it returns `pipe_io_contracts`, `input_form` and `output_form` for one pipe or every pipe, equal to this route's for a closure both accept, with no dry-run sweep.

The verdict body is lean by default: a request that sends neither list gets exactly the structured contract described above, byte-identical to a request that omits both fields. This matters because the highest-frequency callers of `/validate` — editor hooks, CI gates, agent loops — read a handful of fields and discard the rest, and should never pay for bytes they throw away.

Two independent opt-in axes attach more:

- **`render`** produces *rendered text*, attached under a mechanical `rendered_<format>` key. The supported token is `markdown`, which attaches `rendered_markdown` on **both** 200 arms — failure text is exactly what a human-facing surface wants.
- **`views`** attaches a *structured* artifact under a **same-named** top-level field. The supported tokens are `input_form` and `output_form`, each attaching a field of its own name on the **valid arm only**: the descriptors derive from a library that was never assembled when load/parse/wiring failed, so they follow `bundle_blueprint`, `pipe_io_contracts` and `graph_spec` into absence on the invalid arm.

Both lists share the same mechanics, and both are deliberately typed as plain `list[str]` rather than closed enums at the request boundary:

- Each token is resolved **independently** against the server's supported set. A known token is honored; an unknown or unsupported one is **silently dropped — never a 422**. A stale token from an older client must not fail the call, and one bad token in a list does not poison the good ones.
- The lists are treated as **sets**: order-insensitive and deduped.
- They are **independent of each other**. A request may carry both, and each resolves its own tokens against its own supported set. A token is unknown to the other list — sending `render: ["input_form"]` attaches nothing at all.
- Neither ever appears on a no-verdict response. No verdict, no view.

Neither axis is part of the verdict contract: a machine consumer branches on the structured fields, and an extra is a presentation or a projection layered on top. That is what keeps adding a token, or changing what one renders, a non-breaking change.

## Sourcing submitted files

A method sent in `files` needs no sources: each of its bundles is named by its tree path, which is the `location.file` of every item it owns. This section concerns `mthds_contents`, which is being retired, and `mthds_sources` goes with it.

The `mthds_contents` path carries bundle text, not file paths, so by default the runtime cannot tell the client which file an error belongs to — an item's `location` carries no `file`. Send `mthds_sources` parallel to `mthds_contents` to fix this: each source is the logical identity of that content (e.g. the file's path relative to the submitted directory), and the runtime threads it onto the corresponding `blueprint.source`. The source then rides back on both arms — `bundle_blueprint.source` on the valid arm, and `errors[].location.file` on the invalid arm — so a multi-file editor client can map a cross-file diagnostic to the file that owns it. Omit `mthds_sources` (or send `null`) and behavior is exactly as before. The list, when present, must be the same length as `mthds_contents`; a mismatch is a request-shape 422 (it is the caller's wiring bug, caught before the validation sweep runs). A source is a label for diagnostics and nothing more: even one naming a real file on the server is never a directory the server reads from, so a step's template file comes from [`resources`](#sending-the-files-the-steps-read-resources) alone, and an address-based reference is not searched for above it.

## Validating a method tree

A method sent in `files`, or fetched by `method_ref`, is validated whole, as it would run: the runner reads the tree under the standard's rule, writes it into a temporary directory, and validates it as one library directory of the caller's, with the packages it ships in `dependencies` (or, for a `method_ref` package, under its own `.mthds/methods/<name>/`) loaded beside it, so a call into one resolves as on a run. Every bundle is named by its tree path, so `errors[].location.file` names the owning file, and no item names a path on the server.

- **Python is checked by syntax.** Every `.py` file of the tree is read and compiled, never imported or run, whether or not a step names it: a file that does not parse, or is not UTF-8, makes the verdict `is_valid: false` with an item whose `location.file` is the file's tree path and whose `location.line` is the line of the error. A `PipeFunc` step's function is then located in the tree and its form checked statically. As on a run, a tree holding Python is refused with a `501` `pipelex.deployment.custom_code_requires_sandbox` on a deployment that is not sandbox-hosted.
- **A call by address resolves as on a run.** A package the method calls by its address is searched for in the packages the request ships, then among the methods installed on the runner, and is fetched when it is in neither and the runner fetches on a miss, as a run of the same method finds it, so the verdict says what that run would do. This is deliberate, and unlike the crate routes, [`/resolve` and `/codegen`](codegen.md) and [`/pipe-io`](pipe-io.md), which resolve only from what was shipped: their artifacts describe the method as sent, while a verdict answers whether it runs here. A package found nowhere, or whose fetch fails, makes the verdict `is_valid: false`, with a `method.dependency_missing` item naming the package's address as its `name`.
- **The tree is written and loaded off the event loop.** Writing the tree to disk, removing it afterwards, finding its entry pipe for the graph and every load of the validation run in worker threads of the bounded method-load pool, so a slow step, such as a large tree, a fetch on a miss or a sandbox's judgment of the method's `requirements.txt`, never holds up the server's other requests. Deriving the input and output forms and the report's projections from the loaded method, and building the items of a method refused as it loads, each compared with the concepts its domain declares, run in a bounded pool of its own, so loads waiting on a fetch never delay it.
- **The default pipe and the graph follow the tree's entry pipe.** `default_pipe_ref` is the pipe the protocol's rule names, and the graph is drawn from it. A tree with no entry pipe validates with neither `default_pipe_ref` nor `graph_spec` (see [The effective entry pipe](#the-effective-entry-pipe)).
- **Refusals of the tree itself produce no verdict**: a key the tree's rule refuses is a **422** `method.package_invalid` naming the rule as its `reason`, or `security.input_path_refused` for a key leaving the tree's root, a malformed entry a **422** `request.invalid`, a hash the runner does not hold a **422** `request.blobs_missing`, and a tree past its limits a **422** `method.package_invalid` naming the limit, as on a [run](pipe-run.md#sending-a-method-as-a-tree).
- **The `mthds_contents` echo** holds the text of the tree's own bundles.
- **The report names the files each step reads.** `tree_files_read` lists, for each step, the files of the tree it reads, each by its tree path and its use, and `tree_file_readers` lists, for each such file, the steps that read it, so an editor can show which step uses which file and warn before a file a step reads is renamed or removed. The paths are derived from what each step already names, a `PipeDocGen` step's `template_file` and the literal relative URLs of its HTML template, and a `PipeFunc` step's `function_name` located in the tree, with no reference syntax of their own. A file sent in `resources` is named by its key, collapsed as the key is.

## Sending the files the steps read (`resources`)

A method sent in `files` carries the files its steps read in its own tree, each at its path beside the bundle whose step names it, so it needs no `resources`:

```json
{
  "files": {
    "invoicing.mthds": "domain = \"invoicing\"\n...\n[pipe.print_invoice]\ntype = \"PipeDocGen\"\n...\nformat = \"docx\"\ntemplate_file = \"templates/invoice.docx\"",
    "templates/invoice.docx": {"base64": "UEsDBBQABgAIAAAAIQ..."}
  }
}
```

`resources` is being retired on every route that takes it, and a later release refuses it: here and on the run routes it goes with `mthds_contents`, and on the routes that take a method only as a tree, a file the steps read travels inside the tree. Until then, a bundle sent as content has no directory, so a file one of its steps reads from beside the bundle, such as a `PipeDocGen` step's `template_file`, can be sent with it in `resources`. The same field, with the same rules, is accepted by [`/v1/execute` and `/v1/start`](pipe-run.md), [`/v1/pipe-io`](pipe-io.md), and [`/v1/resolve` and `/v1/codegen`](codegen.md#selecting-the-method).

```json
{
  "mthds_contents": ["domain = \"invoicing\"\n...\n[pipe.print_invoice]\ntype = \"PipeDocGen\"\n...\nformat = \"docx\"\ntemplate_file = \"templates/invoice.docx\""],
  "resources": {"templates/invoice.docx": "UEsDBBQABgAIAAAAIQ..."}
}
```

- **Each key is the path a step names**, relative to the bundle and written with forward slashes, exactly as in its `template_file`. `.` segments and repeated slashes collapse, so `./templates/invoice.docx` names the same file; every bundle of the request is read as sitting in one directory. An empty or absolute path, a drive or a network share, or a `..` segment is a **422** `security.input_path_refused`, whose `rule` is `absolute` or `parent_segment`, and a backslash, a colon, or two keys naming the same file is a **422** `request.invalid` naming the field `resources`, each refused before any value is decoded. A method sent as a tree may hold the file instead, beside the bundle whose step names it; beside a tree, each key of `resources` joins it at that path from the tree's root, and a file the tree already holds must have the same bytes (see [Pipe Run](pipe-run.md#sending-a-method-as-a-tree)).
- **Each value is the file's bytes** in standard base64 (RFC 4648, with padding). A value that does not decode is a **422** `request.malformed` whose `reason` is `bad_base64`.
- **Beside inline contents, every file must be one a step names.** A file no step of the bundle reads is a **422** problem with the code `request.invalid`, whose operator view's message lists the unnamed paths: a misspelled key fails loudly rather than leaving its step without its file. This is a request error, never an `is_valid: false` verdict. Beside a tree, a file no step names is kept like any other file of the tree.
- **The sizes are bounded**: at most `MAX_RESOURCES_PER_REQUEST` files (32 by default), each at most `MAX_RESOURCE_FILE_KIB` once decoded (5 MiB by default), and at most `MAX_RESOURCES_TOTAL_KIB` across the request (10 MiB by default). Too many files is a **422** `request.invalid` naming the field `resources`, and a file or a request over its size limit a **413** `request.too_large` giving the `limit` and the `size` in bytes, an oversized file refused on the size its encoded length carries before it is decoded. The whole body stays under `MAX_REQUEST_BODY_MIB` as well.
- **The files make one method tree**, with the request's bundles at its root. A run names that tree by its digest, as it names the tree of a method loaded from a directory, and carries none of the files in its payloads, a remote orchestrator's included: the step that reads one reads it from the tree, through the deployment's method file store. Two files colliding in one tree, such as two keys equal once case-folded, are a **422** `request.invalid` naming the field `resources`.

The files are checked as files on disk are. An `.html` template file is checked against the step's inputs when the bundle loads, and the document engine's template check runs on an office template file in the validation's dry run, where its errors are validation errors on the step. A step whose `template_file` could not be a key, being empty or absolute, or holding a `..` segment, a backslash, a colon or a NUL character, is refused when its bundle is parsed, whatever the request sends: the verdict's one item is located at the step by its `pipe` and by the `field` `pipe.<code>`, and its sentence names the field without repeating the path. A step whose `template_file` could be a key but was not sent is refused at load, and the verdict's `errors[]` holds a `method.resource_missing` item, located at the step, whose `file` parameter is the key the file is expected under.

## Where validation runs

Validation is **`orchestration_mode`-aware**, the same way `/start` is: the runner resolves the effective backend (the deployment default plus the optional per-request `orchestration_mode` override) and dispatches through the bundle-validator registry. Validation is inherently blocking, so there is no delivery axis here — only the backend varies. On the orchestrator-agnostic base — and for `orchestration_mode: direct` — the whole job runs **in-process in one library load on the API side**. On an orchestrator flavor whose mode is selected (e.g. `temporal`), the whole job is **dispatched to a worker** instead, and the API side assembles the same canonical report from the worker's result without loading a library. Either way the verdict is byte-identical: the backend changes, the contract does not. A per-request override the deployment forbids is refused with a 422 `pipelex.deployment.orchestration_override_forbidden`.

The validator is handed the request's `read_scope`, the scope a run of the same request reads under, so a validator that dispatches to a worker can hand it the method's trees through that scope's blob store and the worker read them by digest, as a run's worker reads its method's files under the run's read scope. A tree sent in `files` is already recorded there when the validator is called. A request without a `read_scope` hands the validator none, never the caller's own id, so a dispatched validation stores nothing under a prefix no host lists or erases.

> **Resource note for deployment.** When validation runs in-process (the agnostic base, or `direct` mode), the API server loads the method library to validate, so a deployment that receives large or frequent in-process `/validate` traffic should be sized for that load (memory + CPU for library assembly and the graph dry-run). On a distributed-execution flavor that dispatches validation to a worker, the library work happens worker-side; size the workers accordingly.

The graph is best-effort: a bundle that validates but whose graph dry-run fails still returns 200 on the valid arm, with no `graph_spec`.

The dry runs of one validation, the sweep of its pipes and the graph's dry run together, end within the deadline the deployment sets in `[interpreter.method_limits] max_validation_dry_run_seconds`, three minutes by default, which counts only the time the dry runs take, never the time the method takes to load. A dry run calls no model, so an ordinary method validates well within it. Past it, the dry run under way is stopped and the request answers `200` on the invalid arm, whose one item is [`pipelex.deployment.validation_deadline_exceeded`](../errors/pipelex/deployment/validation_deadline_exceeded.md), naming the deadline in seconds as its `limit`. A validation whose dry runs spend the time their pattern searches may take together, five seconds by default, is refused the same way, with that time as the `limit`. A request cannot change the deadline, and a run of the method has none.

## Who the validation is done for

A validation is not a run, but it still emits telemetry: the sweep's `pipe_dry_run` event and every dry run it performs. The route hands the runtime the caller it is working for — the authenticated user, exactly as a run states it (the single-tenant placeholder when the deployment has no user model), and the request's `analytics_groups`, or none — and the runtime attributes that telemetry to them rather than to the deployment's configured identity. The caller travels with the dispatch, so a validation sent to a worker is attributed the same way. How each telemetry stream then treats the caller is the runtime's decision, described with [`analytics_groups` on a run](pipe-run.md#host-supplied-run-context-storage_scope-and-analytics_groups).

## No-verdict (non-2xx) responses

Only conditions where the endpoint could not produce a verdict are non-2xx, rendered as [RFC 9457 problem documents](error-responses.md):

- **422** — a malformed request body (`request.malformed`), an `mthds_sources` / `mthds_contents` length mismatch, more or fewer than one of `files` / `method_ref` / `mthds_contents`, or a malformed `analytics_groups` (`request.invalid`, naming the field), or a per-request `orchestration_mode` override the deployment does not allow (`pipelex.deployment.orchestration_override_forbidden`) — request-shape errors caught before the runtime.
- **422** on a method tree — a key the tree's rule refuses (`method.package_invalid`, or `security.input_path_refused`), a malformed entry (`request.invalid`), a hash entry the runner does not hold (`request.blobs_missing`), or a tree past its limits (`method.package_invalid`) — see [Validating a method tree](#validating-a-method-tree).
- **422** and **413** on `resources` — a path that cannot name a file inside the bundle (`security.input_path_refused`, or `request.invalid`), a file no step names (`request.invalid`), files that cannot make one tree (`request.invalid`), too many files (`request.invalid`), a file or a request over its size limit (`request.too_large`), or a value that is not base64 (`request.malformed`) — see [Sending the files the steps read](#sending-the-files-the-steps-read-resources).
- **401** — unauthenticated (`auth.missing_credential`, `auth.invalid_credential`, `auth.credential_expired`).
- **`method_ref` resolution failures** — a selector that could not be resolved produced no verdict, so it is never rendered as `is_valid: false`: a malformed reference is a **422** `request.invalid`, a failed fetch a **502** `method.fetch_failed`, no matching package in the repository a **404** `method.not_found`, the sandbox gate on custom Python a **501** `pipelex.deployment.custom_code_requires_sandbox`, and the refusal of Python structure classes a **422** `pipelex.deployment.python_structures_refused` — the same statuses and codes as on the run routes (see the [error table](pipe-run.md#running-a-method-by-address-method_ref)).
- **5xx** — a server fault (including a host-wiring programmer error, surfaced as `runtime.unexpected`).

Read it as one rule: a non-2xx on `/validate` always means "the endpoint could not produce a verdict," never "your bundle is bad."
