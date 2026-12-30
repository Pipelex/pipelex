# Pipe Run

Execute pipelines with flexible input formats. Choose between synchronous execution (wait for completion) or asynchronous execution (non-blocking). Both routes are part of the [MTHDS Protocol](https://mthds.ai) — this server is the protocol's reference implementation.

> **About `files` and MTHDS.** An "MTHDS file" is a Pipelex pipeline definition written in TOML (with the `.mthds` extension), and a method is the folder holding its `.mthds` files with the other files its steps read. Both endpoints below take the method in `files`, a map from each file's path in the method's folder to that file's content, such as `{"summarize.mthds": "domain = \"hello\"\n…"}` — see [Sending a method as a tree](#sending-a-method-as-a-tree). With no `pipe_code`, the run starts at the method's entry pipe, its `main_pipe`; `pipe_code` names another pipe of the method to start at, or, sent alone to `/execute`, a pipe already registered on the server. A published method is run by its address instead, in `method_ref`.
>
> **`mthds_contents` is being retired.** The older field, a JSON array of `.mthds` texts that must include a file declaring `main_pipe` when no `pipe_code` is sent, is still accepted, together with `bundle_b64` and `resources`, but a later release refuses all three. Send the method in `files`.

### Execute Pipeline

Execute a Pipelex pipeline with flexible inputs and wait for completion.

**Endpoint:** `POST /v1/execute`

> **Backend selected by `orchestration_mode`.** `/execute` dispatches through the deployment's `orchestration_mode` (config default + optional policy-gated per-request `orchestration_mode` override), symmetric with `/start` — see [Configuration → Orchestration mode](configuration.md). On the orchestrator-agnostic base (`direct`, the default) it runs **in-process**; a `temporal` flavor dispatches the run to a worker and awaits it. `/execute` is **synchronous** (it returns the full output) and always uses `BLOCKING` delivery — wait-semantics is endpoint-set, never requestable, so there is no fire-and-forget option here (use `POST /v1/start`). A per-request backend override is honored only where the deployment sets `allow_request_orchestration_mode_override = true`; otherwise a token differing from the default is refused with a `422` `pipelex.deployment.orchestration_override_forbidden`.

**Request Body:**

```json
{
  "pipe_code": null,
  "files": {
    "my_method.mthds": "domain = \"my_domain\"\nmain_pipe = \"my_pipe\"\n…"
  },
  "inputs": {
    "input_name": "simple text or object"
  },
  "output_name": null,
  "output_multiplicity": null,
  "dynamic_output_concept_ref": null
}
```

**Request Fields:**

- `files` (object, optional): The method as a map of file entries, the MTHDS standard's method tree: each key a tree path, each value the file's text, `{"base64": "…"}`, or `{"sha256": "…", "size": n}` naming bytes this runner holds — see [Sending a method as a tree](#sending-a-method-as-a-tree). Mutually exclusive with `mthds_contents`, `bundle_b64` and `method_ref`.
- `pipe_code` (string, optional): The code identifying the pipe to execute. Beside a method sent in `files`, it names the pipe to start at in place of the method's entry pipe; beside `method_ref`, it overrides the package's `main_pipe`; sent alone, it must name a pipe already registered on the server.
- `inputs` (PipelineInputs, optional): Flexible input format - see [Input Format: PipelineInputs](#input-format-pipelineinputs) below
- `output_name` (string, optional): Name for the output slot
- `output_multiplicity` (string, optional): Output multiplicity setting (`"single"`, `"variable"`, or a specific number). A main pipe that is a condition or a sequence and gives a list where a single output is asked for, or one value where several are, fails the run with `pipe.output_multiplicity`. One that declares an open list, such as `Text[]`, gives the same list with `"variable"` as without it, and fails the run when a pipe that promised it a list returned one value. A specific number is held to the maximum declared item count in force, and one above it is a `422` `pipelex.deployment.declared_count_over_limit` — see [Declared item count](#declared-item-count-max_declared_item_count).
- `dynamic_output_concept_ref` (string, optional): Override output concept ref
- `dependencies` (object, optional): **Pipelex-API extension.** The method packages the method calls by address that the runner cannot fetch, each a map of file entries keyed by its address — see [Sending the method packages the method calls](#sending-the-method-packages-the-method-calls). Accompanies `files`.
- `method_ref` (string, optional): **Pipelex-API extension.** Run a published method by address instead of inline source — see [Running a method by address](#running-a-method-by-address-method_ref). Mutually exclusive with `mthds_contents` and with a method sent as a tree; `pipe_code` may accompany it to override the package's `main_pipe`.
- `mthds_contents` (list[str], optional): **Being retired: send the method in `files`.** Inline MTHDS file contents as raw strings (always an array, even for a single file). If provided without `pipe_code`, the bundle must contain a file with a `main_pipe` property. Still accepted until a later release refuses it. At most `MAX_MTHDS_FILES_PER_REQUEST` files (128 by default, as many as a `bundle_b64` archive takes), each of at most `MAX_MTHDS_FILE_KIB` (1 MiB by default); past either is a `422` `request.invalid` naming `mthds_contents`.
- `bundle_b64` (string, optional): **Pipelex-API extension, being retired with `mthds_contents`: send the method in `files`.** Base64-encoded zip of the method's folder, read as a map of its entries, which may carry the method packages it calls under `.mthds/methods/<name>/`. Mutually exclusive with `files`.
- `resources` (dict[str, str], optional): **Pipelex-API extension, being retired with `mthds_contents`: put the files in the method's tree, in `files`.** The files the bundle's steps read, such as a `PipeDocGen` step's `template_file`, as a map from the path the step names to the file's bytes in standard base64 — see [Sending the files the steps read](pipe-validate.md#sending-the-files-the-steps-read-resources). It accompanies `mthds_contents` or a method sent as a tree, whose tree each file joins at its path from the root; beside `method_ref`, or with no bundle at all, it is a 422. The job names the method's tree by its digest and carries none of its files: the step that reads one, on an orchestrator that runs the job remotely such as Temporal included, reads it through the deployment's method file store.
- `storage_scope` (string, optional): **Pipelex-API extension.** The prefix every object this run writes lands under — see [Host-supplied run context](#host-supplied-run-context-storage_scope-and-analytics_groups).
- `read_scope` (string, optional): **Pipelex-API extension.** The prefix every stored object this run reads must lie under — see [Host-supplied run context](#host-supplied-run-context-storage_scope-and-analytics_groups).
- `analytics_groups` (dict[str, str], optional): **Pipelex-API extension.** The groups this run's telemetry belongs to, such as `{"organization": "org_acme"}` — see [Host-supplied run context](#host-supplied-run-context-storage_scope-and-analytics_groups).
- `method_key` (string, optional): **Pipelex-API extension.** Your own key of the stored method this run belongs to, sent beside the run's source — see [Run telemetry fields](#run-telemetry-fields).
- `capture_pipe_codes` (boolean, optional): **Pipelex-API extension.** Whether this run's telemetry may carry its pipe codes, overriding the deployment's setting — see [Run telemetry fields](#run-telemetry-fields).
- `max_declared_item_count` (integer, optional): **Pipelex-API extension.** The most items the method may declare for one slot, for this run alone, overriding the deployment's maximum — see [Declared item count](#declared-item-count-max_declared_item_count).
- `max_loop_turns` (integer, optional): **Pipelex-API extension.** The most turns this run may take round one loop of its method, replacing the deployment's `[interpreter.pipe_run] max_loop_turns` for this run, such as a multi-tenant host sending the limit of the caller's plan. A JSON integer of at least 1, otherwise a `422` `request.invalid`. The turn past it fails the run with `pipelex.deployment.loop_turn_limit_exceeded`, naming the loop — see [Loop Turn Limit](../configuration/config-practical/pipe-run-config.md#loop-turn-limit).
- `template_bindings` (list, optional): **Pipelex-API extension.** The office templates the host binds, for this run, to the template roles the method's `PipeDocGen` steps name — see [Template bindings](#template-bindings-template_bindings).
- `pipeline_run_id` (string, optional): **Pipelex-API extension on `/execute`.** The run's id, chosen by the caller as on `/start`: the response and the run's webhooks carry it exactly as sent, and a run of the same caller still in flight under the same id refuses the request with a `409` `pipelex.run.already_exists`. A run id is unique among one caller's runs, not across callers: the caller is the `user_id` the server's authentication binds, a token's `user_id` claim with `AUTH_MODE=jwt` or the identity a trusted proxy forwards, and a server that identifies no caller treats every request as one caller. When absent, the server generates one. It must be one to 128 ASCII letters, digits, `_` or `-`, and neither `untitled` nor `dry_run_untitled`, which are reserved: any other value is a `422` `request.invalid` naming `pipeline_run_id`, before the run is registered.
- `callback_urls` (list[str], optional): **Pipelex-API extension.** The URLs that each receive the run's signed `run.finished` event once it ends, before the response is sent; their delivery never changes the response, but a receiver that never answers delays it by about 51 seconds at most, the delivery's three attempts of 15 seconds and its waits between them. See [Webhooks](webhooks.md).

**Validation Rules:**

- At least one of `files`, `method_ref`, `pipe_code` or a method sent the older way (`mthds_contents` or `bundle_b64`) must be provided
- If only `pipe_code`: Must reference a pipe already registered in the library
- With `files` and no `pipe_code`: the run starts at the method's entry pipe: the `main_pipe` of its root `METHODS.toml`, in a domain exporting it, or, in a method with no manifest, the one `main_pipe` its bundles declare (see [Sending a method as a tree](#sending-a-method-as-a-tree))
- With `mthds_contents` and no `pipe_code`: a file must declare `main_pipe`
- With `pipe_code` beside a method: `pipe_code` specifies which pipe of that method to execute

**Response:**

```json
{
  "pipeline_run_id": "abc123...",
  "created_at": "2026-01-15T12:00:00Z",
  "state": "COMPLETED",
  "finished_at": "2026-01-15T12:00:05Z",
  "main_stuff_name": "result",
  "crate_fingerprint": "9f2c41…",
  "pipe_output": {
    "working_memory": {
      "root": { "result": { "content": { "...": "..." } } },
      "aliases": { "main_stuff": "result" }
    }
  }
}
```

**Response Fields:**

- `pipeline_run_id` (string): Unique identifier for the run.
- `created_at` (string): ISO timestamp when the pipeline was created.
- `state` (string): One of `"RUNNING"`, `"COMPLETED"`, `"FAILED"`, `"CANCELLED"`, `"ERROR"`, `"STARTED"`.
- `finished_at` (string | null): ISO timestamp when the pipeline finished, or `null` if still running.
- `main_stuff_name` (string | null): Key under `pipe_output.working_memory.root` where the main result lives. Use this to extract the typed output: `pipe_output.working_memory.root[main_stuff_name].content`. A `Text`, `Markdown`, `Html` or `JSON` value larger than the runner's inline threshold is not in the response itself: see [Large texts arrive as a reference](#large-texts-arrive-as-a-reference).
- `crate_fingerprint` (string | null): **Pipelex extension.** The fingerprint of the library crate the run's method was loaded into, the identity of its concepts and pipes, which changes with their meaning and not with their formatting or comments; a host records it on its run beside the digest of the method tree that ran. `null` when the run was built from no crate.
- `pipe_output` (object): Result of the pipeline execution. Contains `working_memory` with `root` (every named stuff produced during the run) and `aliases` (built-in name mappings such as `main_stuff`).
- `pipe_output.tokens_usages` (array | null): Per-inference-call token usage in the client wire shape (`TokensUsageRecord`): `model_type`, model name/id, `pipe_code`, job-kind fields, `nb_tokens_by_category`, computed USD `cost` (`null` when the model has no rate table), and ISO timestamps. `null` when usage assembly was off for the run, `[]` when no inference happened. `pipe_output.usage_assembly_error` (string | null) is non-null when usage assembly failed. See the pipelex runtime's [TokensUsage Wire Records](https://docs.pipelex.com/under-the-hood/tokens-usage-wire-records/) for the full field reference.
- `pipe_output.graph_spec` (object | null): Best-effort execution graph of the run — the nodes and edges the run actually traversed. `null` when graph generation was off for the run, which is the `interpreter.pipeline_execution.is_generate_graph` setting (`true` in the packaged config); it does not depend on `runtime.tracing`, whose `is_enabled` selects a trace-emission backend rather than gating assembly. `pipe_output.graph_assembly_error` (string | null) is non-null when assembly ran and failed, which is what distinguishes a failed assembly from generation having been off.
- `pipe_output.result_line` (string | null): the run's [result line](../building-methods/packages.md#result-line), the one line wording what it produced: the `result_line` of the method's manifest rendered against the output, else the line derived from the output's `verdict` field, else `null`. It is evaluated where the run ran and carried back with its output, so a runner of an older release answers no line.
- `pipe_output.pipe_io_artifacts` (object | null): The I/O artifacts describing the graph's data, carried beside `graph_spec` so that wherever the graph travels its description travels with it. It groups the same artifacts `/validate` produces — `pipe_io_contracts`, `input_form` and `output_form` — each keyed by namespaced `pipe_ref`, over the **run library's own pipes**: a dependency package's pipes are keyed by alias in the library but by bare `pipe_ref` in the artifacts, where they would collide with the host's, so they are left out and a graph node contributed by a dependency has no entry here. Holding it with the graph is what lets a viewer show a data node's value rather than only its shape. It is built only when the run generated a graph **and** `interpreter.pipeline_execution.graph.graphs_inclusion.graphspec_json` is on (both default to `true`), and only when `graph_spec` itself came out non-null — so a run with `graphspec_json = false` returns a graph with no artifacts beside it and no error, which is the one case where the two fields disagree. `pipe_output.pipe_io_artifacts_error` (string | null) is non-null when the build ran and failed. See [Pipe Validate](pipe-validate.md) for the artifacts' own field reference.
- `pipe_output.graph_assembly_error`, `pipe_output.usage_assembly_error` and `pipe_output.pipe_io_artifacts_error` are worded for whoever reads them, by the same [view](error-responses.md#views-chosen-by-identity) as an error: the operator reads the failure's own message, and a caller reads a fixed sentence naming the missing part and, in general terms, why. The message is then in the server's log (see [Logging](logging.md#missing-part-lines)). Branch on the field being non-null, never on its text.
- `method_provenance` (object, only on `method_ref` runs): `{address, tag, commit_sha, tree_digest, display_name}` — the package's resolved full address, the requested tag (`null` for a bare address), the commit SHA that was actually fetched, the digest of the method tree the run loaded, and the `display_name` the package's `METHODS.toml` declares (`null` when it declares none). Absent for runs from inline source or a bundle. See [Running a method by address](#running-a-method-by-address-method_ref).

**Errors** are returned as [RFC 9457 `application/problem+json`](error-responses.md) bodies with HTTP 4xx/5xx status codes. The successful response body has no `status`/`error` field — the HTTP status code is the source of truth. An invalid bundle is refused before any pipe runs with a `422` `method.invalid` problem whose `errors` are the same located items validating it gives ([Structured validation errors](error-responses.md#structured-validation-errors)), and a run that fails reports its root fault at the pipe that failed ([Run failures](error-responses.md#run-failures-the-root-fault-located-at-the-failing-pipe)).

#### Large texts arrive as a reference

A `Text`, `Markdown`, `Html` or `JSON` value whose size passes the runtime's inline threshold (`[runtime.storage] inline_text_max_bytes`, 4096 bytes of UTF-8 by default, measured on a JSON value's serialized form) is stored in the run's storage where it is produced, and the response carries its **reference** in place of the value, whatever the size of the output. A content holds one form or the other, never both:

```json
{ "concept": "native.Text", "content": { "text": "A short answer." } }
```

```json
{
  "concept": "native.Text",
  "content": {
    "url": "pipelex-storage://org-1/run-1/generated/9f2c41d07a6b3e58/value.txt",
    "size": 48213,
    "mime_type": "text/plain",
    "preview": "The first few hundred characters of the text…"
  }
}
```

- `url` (string): where the value is stored, a storage URI here, which the runner reads under the run's `read_scope`; a value a caller sent as a URL keeps the URL it was sent with.
- `size` (integer): the stored value's length in bytes.
- `mime_type` (string): `text/plain`, `text/markdown`, `text/html` or `application/json`.
- `preview` (string): the value's first few hundred characters, always its true start.

The value field (`text`, `inner_html`, `json_obj`) is absent from a reference, and the four reference fields are absent from an inline value, not sent as `null`; `Html`'s `css_class` stays inline in both forms. The same holds wherever such a value sits, a nested one included, such as each page's `text_and_images.text` in a `Page[]` output, and for every stuff of `working_memory`, an input sent inline and stored at intake included. Tell a stored text from a file by the concept the output names at that path (`native.Text`, `native.Html`, …), never by its `url` or its `mime_type`, since a `Document` may be `text/plain` too.

A raw HTTP caller reads a referenced value from storage itself; on the hosted API the run's result files and storage routes serve it. The Pipelex SDKs load every reference before they return a result, so a caller using one reads the value inline unless it opts out. The [generated types](codegen.md#loaded-and-wire-shapes) describe both shapes: `Text` parses the loaded value, `TextWire` either form.

---

### Start Pipeline

Start a pipeline execution and get its `pipeline_run_id` back with a `202` ack.

**Endpoint:** `POST /v1/start`

> **Fire-and-forget is a property of this endpoint, honored only by an async-capable backend.** `orchestration_mode` names only the deployment's backend; `/start` sets `FIRE_AND_FORGET` delivery and requires an orchestrator that can honor it. A Temporal deployment (`orchestration_mode = "temporal"`) enqueues the run and returns immediately with a `workflow_id`. On the orchestrator-agnostic base (`orchestration_mode = "direct"`, the default — see [Configuration → Orchestration mode](configuration.md)) the in-process orchestrator is blocking-only, so `/start` is **HONEST**: it refuses with a `501` `runtime.unsupported` naming the capability `asynchronous execution` — use `POST /v1/execute` — rather than silently running blocking and acking. The run's webhooks fire on the async path.

> **`/start` loads nothing: it only hands the run over.** The server reads the method the request carries (it writes a tree sent in `files` or `bundle_b64` into a temporary directory, or fetches a `method_ref`), checks what needs no method (the webhook signing, the orchestration mode, the parameters the host states for the run, such as the scopes, the extras and `pipeline_run_id`) and dispatches. It does not judge the method's `requirements.txt`, load its bundles, select its entry pipe, shape its inputs or open a tracer: the orchestrator's worker does, and is the only process that loads the method. A method whose `requirements.txt` is not met, a method that does not load, inputs that do not fit its entry pipe, or a method with no single entry pipe are therefore no longer refused by `/start` with a `422`: the run ends `FAILED` with the same typed problem (`method.invalid`, `input.missing`, `request.pipe_unspecified` and the like) in its webhooks. A host that must refuse such a start synchronously validates the method first, as the hosted platform does with its validation stamps, and checks the inputs against the input schema its validation returned. Each started method is validated on the worker before it runs (load and dry run), unless `validated_runtime_version` names the runtime version the worker runs.

**Request Body:**

```json
{
  "pipe_code": null,
  "files": {
    "my_method.mthds": "domain = \"my_domain\"\nmain_pipe = \"my_pipe\"\n…"
  },
  "inputs": {
    "input_name": "simple text or object"
  },
  "output_name": null,
  "output_multiplicity": null,
  "dynamic_output_concept_ref": null
}
```

**Request Fields:**

- `files` (object, optional): The method as a map of file entries, the MTHDS standard's method tree: each key a tree path, each value the file's text, `{"base64": "…"}`, or `{"sha256": "…", "size": n}` naming bytes this runner holds — see [Sending a method as a tree](#sending-a-method-as-a-tree). Mutually exclusive with `mthds_contents`, `bundle_b64` and `method_ref`.
- `pipe_code` (string, optional): The code identifying the pipe to execute. Beside a method sent in `files`, it names the pipe to start at in place of the method's entry pipe; beside `method_ref`, it overrides the package's `main_pipe`. Unlike `/execute`, `/start` does not take it alone: the worker that runs a started run loads only the method the request carries, so a `pipe_code` with no method is a `422` `request.invalid` naming `pipe_code`.
- `inputs` (PipelineInputs, optional): Flexible input format - see [Input Format: PipelineInputs](#input-format-pipelineinputs) below. It must be a JSON object: any other JSON value is a `422` `request.invalid` naming `inputs`, before the method is fetched.
- `output_name` (string, optional): Name for the output slot
- `output_multiplicity` (string, optional): Output multiplicity setting (`"single"`, `"variable"`, or a specific number). A main pipe that is a condition or a sequence and gives a list where a single output is asked for, or one value where several are, fails the run with `pipe.output_multiplicity`. One that declares an open list, such as `Text[]`, gives the same list with `"variable"` as without it, and fails the run when a pipe that promised it a list returned one value. A specific number is held to the maximum declared item count in force, and one above it is a `422` `pipelex.deployment.declared_count_over_limit` — see [Declared item count](#declared-item-count-max_declared_item_count).
- `dynamic_output_concept_ref` (string, optional): Override output concept ref
- `dependencies` (object, optional): **Pipelex-API extension.** The method packages the method calls by address that the runner cannot fetch, each a map of file entries keyed by its address — see [Sending the method packages the method calls](#sending-the-method-packages-the-method-calls). Accompanies `files`.
- `method_ref` (string, optional): **Pipelex-API extension.** Run a published method by address instead of inline source — see [Running a method by address](#running-a-method-by-address-method_ref). Mutually exclusive with `mthds_contents` and with a method sent as a tree; `pipe_code` may accompany it to override the package's `main_pipe`.
- `mthds_contents` (list[str], optional): **Being retired: send the method in `files`.** Inline pipeline definitions (always an array, even for a single file). If provided without `pipe_code`, must have a `main_pipe` property. Still accepted until a later release refuses it. At most `MAX_MTHDS_FILES_PER_REQUEST` files (128 by default, as many as a `bundle_b64` archive takes), each of at most `MAX_MTHDS_FILE_KIB` (1 MiB by default); past either is a `422` `request.invalid` naming `mthds_contents`.
- `bundle_b64` (string, optional): **Pipelex-API extension, being retired with `mthds_contents`: send the method in `files`.** Base64-encoded zip of the method's folder, read as a map of its entries, which may carry the method packages it calls under `.mthds/methods/<name>/`. Mutually exclusive with `files`.
- `resources` (dict[str, str], optional): **Pipelex-API extension, being retired with `mthds_contents`: put the files in the method's tree, in `files`.** The files the bundle's steps read, such as a `PipeDocGen` step's `template_file`, as a map from the path the step names to the file's bytes in standard base64 — see [Sending the files the steps read](pipe-validate.md#sending-the-files-the-steps-read-resources). It accompanies `mthds_contents` or a method sent as a tree, whose tree each file joins at its path from the root; beside `method_ref`, or with no bundle at all, it is a 422. The job names the method's tree by its digest and carries none of its files: the step that reads one, on an orchestrator that runs the job remotely such as Temporal included, reads it through the deployment's method file store.
- `storage_scope` (string, optional): **Pipelex-API extension.** The prefix every object this run writes lands under — see [Host-supplied run context](#host-supplied-run-context-storage_scope-and-analytics_groups).
- `read_scope` (string, optional): **Pipelex-API extension.** The prefix every stored object this run reads must lie under — see [Host-supplied run context](#host-supplied-run-context-storage_scope-and-analytics_groups).
- `analytics_groups` (dict[str, str], optional): **Pipelex-API extension.** The groups this run's telemetry belongs to, such as `{"organization": "org_acme"}` — see [Host-supplied run context](#host-supplied-run-context-storage_scope-and-analytics_groups).
- `method_key` (string, optional): **Pipelex-API extension.** Your own key of the stored method this run belongs to, sent beside the run's source — see [Run telemetry fields](#run-telemetry-fields).
- `capture_pipe_codes` (boolean, optional): **Pipelex-API extension.** Whether this run's telemetry may carry its pipe codes, overriding the deployment's setting — see [Run telemetry fields](#run-telemetry-fields).
- `max_declared_item_count` (integer, optional): **Pipelex-API extension.** The most items the method may declare for one slot, for this run alone, overriding the deployment's maximum — see [Declared item count](#declared-item-count-max_declared_item_count).
- `max_loop_turns` (integer, optional): **Pipelex-API extension.** The most turns this run may take round one loop of its method, replacing the deployment's `[interpreter.pipe_run] max_loop_turns` for this run, such as a multi-tenant host sending the limit of the caller's plan. A JSON integer of at least 1, otherwise a `422` `request.invalid`. The turn past it fails the run with `pipelex.deployment.loop_turn_limit_exceeded`, naming the loop — see [Loop Turn Limit](../configuration/config-practical/pipe-run-config.md#loop-turn-limit).
- `template_bindings` (list, optional): **Pipelex-API extension.** The office templates the host binds, for this run, to the template roles the method's `PipeDocGen` steps name — see [Template bindings](#template-bindings-template_bindings).
- `callback_urls` (list[str], optional): **Pipelex-API extension.** The URLs that each receive the run's signed `run.finished` event once it ends. See [Webhooks](webhooks.md).
- `validated_runtime_version` (string, optional): **Pipelex-API extension, read by `/start` alone.** The Pipelex runtime version whose validation passed this method, as the host's validation stamp for the method's tree records it. A worker running that version does not validate the method again, its only load being the one the run needs; with no value, or another version, the worker validates the method (load and dry run) before it runs and fails the run with the invalid verdict when it is invalid. It is one to 64 letters, digits, `.`, `+`, `_` or `-`; anything else is a `422` `request.invalid`.

**Validation Rules:**

- One of `files`, `method_ref` or a method sent the older way (`mthds_contents` or `bundle_b64`) must be provided: a `pipe_code` sent alone is a `422` `request.invalid` on `/start`, since the worker holds no library of registered pipes
- With `files` and no `pipe_code`: the run starts at the method's entry pipe: the `main_pipe` of its root `METHODS.toml`, in a domain exporting it, or, in a method with no manifest, the one `main_pipe` its bundles declare (see [Sending a method as a tree](#sending-a-method-as-a-tree)), which the worker selects as it loads the method
- With `mthds_contents` and no `pipe_code`: a file must declare `main_pipe`
- With `pipe_code` beside a method: `pipe_code` specifies which pipe of that method to execute

**Important Notes:**

- This endpoint answers `202 Accepted` immediately with a `StartAck` carrying the `pipeline_run_id`
- The pipeline continues executing in the background
- `pipe_output` will be `null` in the response (pipeline hasn't completed yet)
- The request body MAY carry a client-supplied **`pipeline_run_id`**: this server honors it, and the `StartAck.pipeline_run_id` echoes it back. When absent, the server generates one. (`StartAck.pipeline_run_id` is always authoritative — protocol rule.) The id follows the same rule as on `/execute`: one to 128 ASCII letters, digits, `_` or `-`, never `untitled` or `dry_run_untitled`, and any other value is a `422` `request.invalid` naming `pipeline_run_id`.
- The server keeps nothing of a started run: it opens no library, tracer or run registry entry for it, and the temporary directory a tree was written into is removed once the orchestrator's `start` returns, the orchestrator having handed the method to its worker. A `/start` under a `pipeline_run_id` that a run of the same caller still in flight on this server holds, such as an `/execute`, is refused with a `409` `pipelex.run.already_exists`; one the orchestrator still holds a run under is refused by the orchestrator, and either is accepted once that run is gone.

**Response (202):**

```json
{
  "pipeline_run_id": "abc123...",
  "created_at": "2026-01-15T12:00:00Z",
  "state": "STARTED",
  "finished_at": null,
  "main_stuff_name": null,
  "pipe_output": null,
  "workflow_id": "pipeline-abc123...",
  "crate_fingerprint": null
}
```

**Response Fields:**

- `pipeline_run_id` (string): Unique identifier for the run. Use this to correlate the run's webhooks (see [Webhooks](webhooks.md)).
- `created_at` (string): ISO timestamp when the pipeline was started.
- `state` (string): Always `"STARTED"` from this endpoint — the pipeline is queued, not finished.
- `finished_at` (null): Always `null`; the pipeline hasn't completed.
- `main_stuff_name` (null): Always `null`; the run's result is read once it ends.
- `pipe_output` (null): Always `null`; the result isn't ready yet.
- `workflow_id` (string | null): The async orchestrator's workflow ID. A `202` ack is only ever returned by an async-capable backend (e.g. a Temporal flavor), so this carries that orchestrator's id; the in-process `direct` base never acks here — it returns a `501` `runtime.unsupported` instead.
- `method_provenance` (object | null): `{address, tag, commit_sha, tree_digest, display_name}` for a `method_ref` run — see [Running a method by address](#running-a-method-by-address-method_ref); `null` for runs from inline source or a bundle.
- `crate_fingerprint` (null): **Pipelex extension.** Always `null` on `/start`: no crate is built before the run is handed over, the worker builds it as it loads the method. The `/execute` result carries it.

**Errors** follow the same convention as `/execute`: HTTP 4xx/5xx with an [RFC 9457 `application/problem+json`](error-responses.md) body.

#### Webhooks (optional)

`POST /v1/start`, like `POST /v1/execute`, accepts **`callback_urls`**, a **pipelex-api extension**: a list of HTTP(S) endpoints that each receive the signed `run.finished` event when the run ends. The server needs a signing secret, `CALLER_WEBHOOK_SECRET`, to accept them, and a deployment may also configure a completion target of its own, `COMPLETION_CALLBACK_URL`, which every `/start` run notifies. See [Webhooks](webhooks.md) for the event, its signature, the delivery and the completion target.

---

## Sending a method as a tree

A method is more than its bundles: a custom `PipeFunc`'s Python, a `PipeDocGen` step's template, a `requirements.txt`, a `METHODS.toml`. Both `/execute` and `/start`, and [`/validate`](pipe-validate.md), take the whole method as a **method tree**, the MTHDS standard's unit of a method, in one of two mutually exclusive forms:

- `files`: a **map of file entries**, the standard's form, and the way to send a method. Each key is the file's tree path, its path relative to the method's folder, and each value one of three entries: the file's text as a JSON string, `{"base64": "…"}` for bytes that are not text, or `{"sha256": "…", "size": n}` naming bytes this runner already holds in its [blob store](#sending-files-by-hash). One request may mix all three.
- `bundle_b64`: a base64-encoded **zip** of the method's folder, a Pipelex-API extension, read as a map of its entries. It is being retired with `mthds_contents`.

The older `mthds_contents`, which carries only `.mthds` text, and `resources`, which carries the files its steps read beside it, are being retired too: a later release refuses `mthds_contents`, `bundle_b64` and `resources`, and a method sent in `files` needs none of them.

```json
{
  "files": {
    "main.mthds": "domain = \"demo\"\nmain_pipe = \"crunch\"\n\n[pipe.crunch]\ntype = \"PipeFunc\"\ndescription = \"Crunch numbers\"\ninputs = { data = \"Text\" }\noutput = \"Text\"\nfunction_name = \"pipe_func.crunch\"\n",
    "pipe_func.py": "def crunch(working_memory):\n    return \"...\"\n",
    "templates/logo.png": { "base64": "iVBORw0KGgo…" },
    "templates/invoice.docx": { "sha256": "3e9b68b71cc667168399f0bccfb64b2d16314cdc0ed78fac4819aba0dda121a0", "size": 18342 }
  },
  "inputs": { "data": "1,2,3" }
}
```

**One rule for every path.** The map is the tree: the runner reads it with the standard's reader and holds every key to the tree's one rule, whatever form the method came in. A key that is not a tree path (absolute, with a `.` or `..` segment, an empty segment, a backslash, a colon), a key the membership rule keeps out of every tree (a dotfile or a file under a dot directory such as `.mthds/`, `.git/` or `.env`, `__pycache__/`, `node_modules/`), one key given twice, two keys naming one file once normalized, or a file that is another entry's directory is a `422` `method.package_invalid` whose `reason` is the standard's refusal code, such as `invalid_tree_path`, `excluded_name`, `duplicate_key` or `path_collision`, and whose `path` is the first name it refuses; a key that would leave the tree's root, absolute or climbing with `..`, is the security refusal `security.input_path_refused`, naming the `rule` it broke, never the path. A malformed entry, such as a size written `13.0`, is a `422` `request.invalid` naming the field. A zip's member names are judged by the same rule, so a name given twice in an archive is a duplicate key.

**The tree is written whole and loaded as the caller's.** The runner writes the tree into a temporary directory, exactly as the map holds it, and loads it as one library directory that belongs to the caller: every bundle is a member of the tree and is named by its tree path, every other file is one a step may read where the bundle sits, a `PipeDocGen` template beside its bundle or a `PipeFunc` module at the tree's import root, and a refusal of the load is the caller's `422`, or an `is_valid: false` verdict on `/validate`, naming files by their tree paths and never by the directory on the server. The directory is written in a worker thread of the bounded method-load pool, off the server's event loop, and removed there once the request returns, whether it succeeded, failed or was cancelled. The run's job names the tree by its digest, so an orchestrator that runs the job remotely reads its files from the deployment's method file store.

**The entry pipe.** With no `pipe_code`, the run starts at the pipe the MTHDS protocol's rule names: the `main_pipe` of the `METHODS.toml` at the tree's root, in the bundle of a domain exporting it, or, in a tree with no manifest, the one `main_pipe` its bundles declare. A manifest declaring none, or bundles declaring none or several, is a `422` `request.pipe_unspecified`, which names the bundles' `main_pipe`s as its `candidates` when they declare several; name the pipe with `pipe_code` instead. A manifest `main_pipe` that no bundle of a domain exporting it defines is a `422` `method.pipe_unresolved`, and one that bundles of several domains exporting it define is a `422` `method.ref_ambiguous`. [`POST /v1/pipe-io`](pipe-io.md#pipe-selection) describes the same entry pipe and answers the same codes.

**Limits.** A tree is bounded before any of its bytes is read, on the sizes its entries state, and again once read: at most `MAX_METHOD_TREE_FILES` files (default 1,000), `MAX_METHOD_TREE_FILE_KIB` per file (default 32 MiB) and `MAX_METHOD_TREE_TOTAL_KIB` in all (default 64 MiB), each tree of a request counted on its own, and, across the method's tree and the dependency trees beside it, at most `MAX_METHOD_DEPENDENCIES` dependency trees (default 32) and `MAX_METHOD_REQUEST_TOTAL_KIB` in all (default 128 MiB), refused with a `422` `method.package_invalid` whose `reason` names the limit, `too_many_files`, `file_too_large`, `tree_too_large`, `too_many_dependencies` or `method_too_large`, and whose `limit` gives it. A `bundle_b64` archive is also bounded as an archive: a member-count ceiling (`MAX_BUNDLE_FILES`) and a decompressed-size ceiling (`MAX_BUNDLE_TOTAL_KIB`), each a `422` `method.package_invalid` with the reason of its own limit, `bundle_too_many_files` or `bundle_too_large`, its decompression bounded so a zip bomb cannot expand past the ceiling, and an oversized `bundle_b64` refused on its encoded length before it is decoded, as a `413` `request.too_large`. Supplying both `bundle_b64` and `files` is a `422` `request.invalid`, invalid base64 or a corrupt zip a `422` `request.malformed` with the reason `bad_base64` or `bad_zip`, an archive holding no file a `422` `request.invalid` naming `bundle_b64`, and a tree holding no `.mthds` bundle of its own a `422` `method.package_invalid` with the reason `no_bundle`.

**Files sent in `resources` join the tree.** Beside a tree, each file of [`resources`](pipe-validate.md#sending-the-files-the-steps-read-resources) is added at its path from the tree's root: a file the tree already holds must have the same bytes, or it is a `422` `request.invalid` naming the field `resources`, and a file no step names is kept like any other file of the tree. The tree they make is held to the tree's limits again, so files that take it past one are a `422` `method.package_invalid` naming the limit.

**Sandbox-hosted only for custom Python.** A tree that holds any `.py` file is honored **only on a sandbox-hosted deployment**, where the load reads the source without importing it and execution happens in an isolated sandbox. On a deployment that is not sandbox-hosted it is refused with a `501` `pipelex.deployment.custom_code_requires_sandbox`, whose `origin` is `bundle`, before anything is written: running caller-supplied code in-process is never done implicitly. A tree without Python is accepted on any deployment. The same rule holds for a package the method calls by address that the server fetches on a miss, or fetched for an earlier request: on a deployment that is not sandbox-hosted, such a package holding any `.py` file is refused when the method loads, before any of its bundles is read, with the same `501`, whose `origin` is `package`.

**No Python structure classes.** A structure class (a `StructuredContent` subclass) can only be used by importing its module into the runner's own process, which a sandbox-hosted deployment never does, so a tree whose Python declares one is refused with a `422` problem, `pipelex.deployment.python_structures_refused`, before anything is loaded; its operator view's message names each file and class. The rule is the same however the method arrives: sent as a tree, or fetched by `method_ref`. Declare the types as MTHDS concepts with inline structures instead; a PipeFunc returns them by importing the classes the sandbox generates from those concepts (`from structures import <domain>__<Concept>`). The `structures` module that `pipelex build structures` writes is accepted as long as it is left as generated, and it is not sent to the sandbox, which generates its own.

**Requirements are checked against the sandbox.** A `requirements.txt` at the root of the tree declares the packages its Python imports, one PEP 508 requirement per line (see [Method Trees](../building-methods/method-trees.md#python-packages-requirementstxt)). Nothing is installed into a running sandbox: the packages the deployment states its PipeFunc sandbox offers for the method's requirements are the whole offer, a fixed package set or an environment the deployment builds for those requirements, and a method asking for a package the sandbox does not offer, or for a version it does not offer, is refused before the method loads and before anything is dispatched with a `422` `method.invalid`, the problem an invalid bundle is refused with, whose `errors` hold one `method.dependency_missing` item per requirement not met, located at `location.file` `requirements.txt` and the requirement's `location.line`, its `params` naming the distribution that fails it (`name`) and why (`reason`: `not_found`, or `no_matching_version` for a version the requirement refuses). A deployment that can build no environment holding the requirements refuses them with the same `422`, its one `method.dependency_missing` item located on the file alone, and its own explanation in the operator's `diagnostics`. A line the standard refuses, such as `-r base.txt`, a URL or a comment after a requirement, is the same `422` with a `method.package_invalid` item on the line, whose `reason` is `requirements_invalid`. These are the items [`/validate`](pipe-validate.md) gives the same tree, and the ones a local run of the method is refused with. The refusal names the file by its tree path, `requirements.txt`, and no path on the server:

```json
{
  "type": "https://mthds.ai/errors/method.invalid",
  "title": "The method does not validate",
  "status": 422,
  "detail": "The method does not validate.",
  "code": "method.invalid",
  "domain": "method",
  "retry": "no",
  "next_step": {"kind": "change_method", "detail": "Fix each fault the problem's errors list, then validate the method again."},
  "errors": [
    {
      "code": "method.dependency_missing",
      "detail": "The method depends on the requirement 'pydantic', which is not available here (reason: no_matching_version).",
      "params": {"kind": "requirement", "name": "pydantic", "reason": "no_matching_version"},
      "location": {"file": "requirements.txt", "line": 2}
    }
  ],
  "request_id": "9f2c1ab3-…"
}
```

A deployment that states no package set for its sandbox refuses every method declaring requirements with a `500` (`PipeFuncPackageSetUnstatedError`), a fault of its configuration, and so does a method of the server's own library directories whose requirements are not met (`HostLibraryRequirementsError`), whose message is withheld from the caller. A `method_ref` package is checked the same way, on a run as on [`/validate`](pipe-validate.md), where the refusal is an `is_valid: false` verdict located on the requirement's line.

### Sending files by hash

This runner keeps a **blob store**, declared by `blob_store: true` in [`GET /v1/version`](index.md), so a sender uploads each file at most once and then sends the method by hash: a second run of an unchanged method uploads nothing, and editing one template uploads one file. These are the MTHDS Protocol's blob routes.

1. The sender lists its method's tree and computes each file's SHA-256 and the tree's digest.
2. It asks `POST /v1/blobs/missing` which blobs the runner lacks, sending `{"blobs": [{"sha256": "…", "size": n}, …], "digest": "sha256:…"}`, the `digest` being optional.
3. It uploads each missing blob as the answer says: the blob's bytes as the whole body of a request with the answer's `method` to its `url`, carrying exactly its `headers`.
4. It sends the run, or the validation, with a hash entry for each file it chose to send by hash.

The answer is `{"missing": [{"sha256": "…", "size": n, "upload": {"method": "PUT", "url": "…", "headers": {"content-type": "application/octet-stream"}}}, …]}`, listing only the blobs the runner does not hold; an empty list means there is nothing to upload. Each target is the runner's own `PUT /v1/blobs/{sha256}`, its query signed for that hash and the caller's scope and valid for `BLOB_UPLOAD_URL_TTL_SECONDS` (default an hour). The target starts with `PUBLIC_BASE_URL` when the deployment sets it, the address its clients reach the API at, which a deployment behind a proxy terminating TLS or adding a path prefix sets, and otherwise with the URL the request arrived at. The upload route needs no bearer token, since the signed target is its authorization: a missing, malformed, forged or expired signature is a `403` `auth.forbidden` whose `requirement` is `signed_upload_target`, a body whose SHA-256 is not the path's a `422` `request.invalid` naming the field `body`, and a body past `MAX_METHOD_TREE_FILE_KIB` a `413` `request.too_large`. A blob is written whole and never changed, so uploading bytes the runner holds answers `204` and changes nothing. On `POST /v1/blobs/missing`, one hash listed with two sizes is a `422` `request.invalid` naming the field `blobs`, and blobs past the tree limits a `422` `method.package_invalid` naming the limit, both before anything is uploaded.

**Writes are create-only.** The runner creates a blob, or a tree's listing, only when its key holds nothing, and never replaces an object already there: on S3 the write carries `If-None-Match: *` and its SHA-256 as `x-amz-checksum-sha256`, which S3 checks against the body, on GCS it is conditional on generation 0, and on the local filesystem the file is created through a hard link, so the local storage's folder must sit on a filesystem that supports them. A key already holding an object is the object already held, the same bytes since the key is their hash, and the write succeeds without changing it. A deployment's bucket can therefore refuse every unconditional write under `blobs/` and `trees/` without refusing any of the runner's, as the hosted platform's does.

**Sizes.** A blob is held at a size, which the runner reads from the storage's metadata without reading the bytes. `POST /v1/blobs/missing` lists a blob the runner does not hold at the size the sender states, an object held at another size included. Its upload then tells the two cases apart: bytes of the size held are the ones held, and change nothing, while bytes of another size mean the object held is damaged, which only a storage that does not publish a write whole could leave, a `500` `pipelex.storage.damaged` naming the kind of storage, whose verdict is not to retry, since nothing writes over a blob and the deployment's operator removes the object for it to be uploaded again. On a run or a validation, every hash entry is read in one request, a bounded number at a time, which reads at most one byte more than the size the entry states, so the bytes read stay within the sizes the request states however large the object held is. A hash the runner holds at another size than the entry states, which that read shows, is a `422` `request.invalid` naming the field the entry is in, since the bytes under a hash have one size and uploading them again would change nothing, so the entry's size is the one to correct; the operator view's `diagnostics.message` names each such hash with the size it is held at, which the runner looks up from the storage's metadata when the read stopped short of the object's end. Bytes read at the size their entry states are checked against their hash; bytes that do not hash to their key mean the storage holds a damaged object, a `500` `pipelex.storage.damaged` naming the kind of storage, whose verdict is not to retry, since a retry reads the same object. In both cases the operator repairs it by removing the object the line `Stored blob bytes do not match their hash` names under `blob_sha256`, for it to be uploaded again.

**The bytes are checked last.** A map's keys are judged first, then the entries of the keys the tree's rule admits, and the bytes a hash entry names last, as the MTHDS Protocol orders a map's refusals: a map refused for a key or for a malformed entry is refused for it before any blob is read, so a hash entry under a refused key is never looked up, and `request.blobs_missing`, a hash held at another size and a damaged object answer only a map that breaks no other rule. A sender therefore never uploads blobs for a map the runner refuses anyway.

**The digest shortcut.** Once the runner has read a request's tree in full, it records the tree's listing beside its blobs, after every file it names is held, and an upload never records one. A validation records it only when its request carries a `read_scope`: without one, its scope would be the caller's own id, where a dry run must leave nothing stored. Asking `POST /v1/blobs/missing` with the digest of a recorded tree then answers an empty list in one lookup, however many files the tree has, when every blob listed is a file of that tree; a blob outside it is looked up as if no digest were sent.

**Scopes.** Blobs live in the deployment's configured storage, under `<scope>/blobs/<sha256>`, and recorded listings under `<scope>/trees/<digest>`. The scope is the request's `read_scope`, which a multi-tenant host sends for the organization it serves (a query parameter on `POST /v1/blobs/missing`, a body field on the run and validate routes), else the caller's own id, so a hash entry resolves only in the caller's own blobs and asking whether a hash is held tells a caller nothing of another's files. On a `jwt` deployment a sent scope must lie under the caller's own id, else a `403` `auth.forbidden` whose `requirement` is `read_scope_under_caller` (see [Host-supplied run context](#host-supplied-run-context-storage_scope-and-analytics_groups)). A hash entry the runner does not hold, at the size it states, is a `422` `request.blobs_missing` whose `missing_blobs` parameter lists the hashes to upload before sending the request again.

**Signing key.** Each process draws its own signing key unless `LINK_SIGNING_KEY` is set, the key that signs the download links of the [storage transport](storage-transport.md) too, each kind of link under a purpose of its own. A deployment serving one API through several instances or several worker processes (`uvicorn --workers N`, or a host that sets `WEB_CONCURRENCY`) must set it, the same on every instance and every worker, since an upload may reach another process than the one that named its target.

### Sending the method packages the method calls

A method can call a pipe of another method package by its address, such as `github.com/Pipelex/methods/documents->documents.extract_page_contents_and_views`. A request can carry that package with the method, so the run needs no copy installed on the server and no fetch:

- **With `files`**, send each package in `dependencies`, a map from the package's address to the package's own map of file entries, its `METHODS.toml` at its root declaring that address. A package keyed by another address than its manifest declares is a `422` `request.invalid` naming the field `dependencies`, and so is `dependencies` without `files`.
- **In a `bundle_b64` archive**, put each package under `.mthds/methods/<name>/`, with its `METHODS.toml` at `.mthds/methods/<name>/METHODS.toml`, which is the layout of a local method store. The store's `.provenance.json` sidecar is left out of the package.

```text
bundle.mthds
.mthds/methods/documents/METHODS.toml
.mthds/methods/documents/documents.mthds
```

- **A reference finds the package by its manifest.** The package that answers is the one whose `METHODS.toml` declares the referenced address and name. A reference pinned with `@<tag>` is answered by the shipped copy too, and the server logs a warning when the copy's `version` is not that tag.
- **The shipped copy comes first.** The server searches the shipped packages before the copies installed on it and before fetch-on-miss, so a shipped package wins over an installed copy of the same address, and it runs even where fetching is disabled or the address is not one the server can fetch. It serves this request alone: nothing is installed.
- **It is a tree of its own.** Each package is written into a methods directory of its own, never into the method's tree, so its domains never merge with the method's, and a method whose only bundles are shipped ones is refused as holding no bundle of its own. Its keys are held to the tree's rule as the method's are.
- **Its Python never runs in the server's process.** A `.py` file in a shipped package counts for the sandbox gate like any other. On a sandbox-hosted deployment, a shipped package whose Python declares a structure class is refused with the same `422` `pipelex.deployment.python_structures_refused`, as a package fetched by address is.
- **A shipped bundle that does not parse refuses the run** with the `422` verdict, whose items name the file as `<address>/<path inside the package>`, never by a path on the server.

Two shipped packages a reference could not tell apart, whose manifests declare the same address and name compared without regard to case, the name being the directory's when the manifest has none, are a `422` `method.package_invalid` with the reason `dependency_address_collision`, whose `path` is the second package's directory, since nothing but their order would decide which one answers. In an archive, a package directory without a valid `METHODS.toml` is a `422` `method.package_invalid` with the reason `manifest_missing` or `manifest_invalid`, naming the manifest's path, and any other entry under `.mthds/`, such as a file directly under `.mthds/methods/`, one under a directory whose name no package's directory can take, such as a dot directory, or a package's own `.mthds/` store, is refused by the tree's rule; a package fetched by `method_ref` holds its `.mthds/methods/` to the same rule, its other entries left out of its tree. A package whose manifest declares no name takes the last segment of its address, which must then be a name a directory can take: a dependency keyed by an address ending in `.` or `..` with a nameless manifest is a `422` `method.package_invalid` with the reason `package_name_invalid`.

The validation of a method sent as a tree, or fetched by `method_ref`, resolves the packages it calls as the run does, its shipped packages first, then the methods installed on the server and a fetch on a miss, so `/validate` resolves a dependency the run would resolve (see [Validating a method tree](pipe-validate.md#validating-a-method-tree)). Both write the method to disk and load it in worker threads of the bounded method-load pool, off the server's event loop, so a large tree or a slow load never holds up the server's other requests.

**A package the server fetches is checked against the method's `methods.lock`.** When the method, sent as `files` or in a `bundle_b64` archive or fetched by `method_ref`, carries a `methods.lock` at the root of its tree, a package it calls by address that the server fetches on a miss, or finds installed by an earlier fetch of its own, must have the tree digest the lock records for that address. A different digest refuses the run with a `422` `security.integrity_mismatch`, whose `dependency` names the address, and the operator's `diagnostics` name the digest and version the lock records and the version and digest that were fetched; `/validate` answers the same `422`, as a security refusal is never a verdict, and the deployment logs the refusal's security event. A lock naming another version than the one fetched refuses the run as well, since the version is part of the package's tree, and the server never fetches the locked version in place of the reference. A lock that does not name the address, or no lock, checks nothing, and a package shipped with the request is not checked, as it travels with the lock. The lock is read only when a dependency the method calls resolves to a copy the server fetched, for this request or an earlier one. A lock the server then cannot read, such as one written before tree digests that records a `hash`, refuses the run with a `422` verdict whose item is `method.package_invalid` with the reason `lock_invalid` and the `path` `methods.lock`. See [Include by Address: Fetch-on-Miss](../building-methods/packages.md#include-by-address-fetch-on-miss).

---

## Running a method by address (`method_ref`)

Both `/execute` and `/start` accept **`method_ref`** — a globally resolvable address of a published method package, resolved **by this server** (a Pipelex-API extension; the hosted-only catalog selector `method_id` is a different, platform-resolved field that never reaches this runner):

```json
{
  "method_ref": "github.com/Pipelex/methods/documents@v0.1.0",
  "inputs": { "document": "https://example.com/report.pdf" }
}
```

**The reference grammar is `<address>[@<tag>]`.** The address is `github.com/<owner>/<repo>` optionally followed by a package selector within the repository (`github.com` only for now). A bare address means the repository's default branch at HEAD; `@<tag>` pins the repository at that **git tag** (recommended form `vX.Y.Z`) — branch names are refused, so a reference can never silently track a moving branch. Full browser URLs (`https://github.com/...`, including `/tree/<branch>/...` deep links) are accepted and normalized.

**Resolution.** The server fetches the repository (shallow clone, at the tag when one is named, bringing the package's files alone), records the **commit SHA** of what was fetched, and locates the requested package **by manifest identity**: it scans the clone for `METHODS.toml` manifests and selects the one whose declared address (plus `name`, for a package in a library repo) equals the requested address — never by directory path. It then reads the package's directory **from the commit's git objects**, never from the clone's working tree, and lists it as a method tree under the standard's rule: the package is a tree like one [sent as `files`](#sending-a-method-as-a-tree), written whole and loaded as the caller's, its templates and Python beside its bundles, and the packages it ships under its own `.mthds/methods/<name>/` become dependency trees ([Sending the method packages the method calls](#sending-the-method-packages-the-method-calls)), under the same refusals. The packages it ships are counted before any tree is listed, and more than `MAX_METHOD_DEPENDENCIES` of them are refused. Matching the package's `.gitignore` files and its manifest's `exclude` patterns is bounded in steps, `PIPELEX_MAX_FETCHED_PACKAGE_MATCH_STEPS` (5,000,000 by default) for the package's own tree and as many again shared in equal parts by the packages it ships; a tree past its part is a `422` `method.package_invalid` whose `reason` is `too_many_match_steps` and whose `limit` gives it. A package of 256 files under 200 ordinary patterns takes some hundred thousand steps.

**Private repositories.** The server's git reads none of its user's git configuration or credentials, so a fetch reaches public repositories alone, unless the operator names a token for the repository's GitHub owner in `PIPELEX_METHOD_FETCH_TOKENS` ([Configuration](configuration.md)). A request never carries a token.

**Entry pipe.** The pipe to run is the tree's entry pipe by the protocol's rule, the package manifest's `main_pipe`; an explicit `pipe_code` in the request overrides it (to run another pipe from the fetched package).

**Provenance.** The response carries `method_provenance = {address, tag, commit_sha, tree_digest, display_name}` — on `/execute` only for `method_ref` runs, on the `/start` ack as a nullable field. Tags can move; the recorded SHA is what keeps a run explainable after the fact, and `tree_digest` names the exact tree the run loaded. `display_name` is the human-readable name the package's `METHODS.toml` declares at that commit, such as `Slide Designer`, which a host can name the run's method by, and `null` when the manifest declares none.

**Custom Python follows the tree rules, plus one more.** What decides is *where the code would execute*: `.mthds` content is data, always acceptable. On a deployment that is **not** sandbox-hosted, a fetched package carrying any `.py` is refused with a `501` `pipelex.deployment.custom_code_requires_sandbox`, whose `origin` is `package`. On a sandbox-hosted deployment, PipeFunc `.py` is accepted (the runner never imports it: validation reads its text, and each PipeFunc call runs in the isolated sandbox, which receives the files of the step's tree) — but a package declaring **Python structure classes** (`StructuredContent` subclasses) is refused with a `422` (`pipelex.deployment.python_structures_refused`), exactly as a tree sent with the request is: see [No Python structure classes](#sending-a-method-as-a-tree).

**Errors.** Every resolution failure is an RFC 9457 `problem+json` named by its code (see [Error responses](error-responses.md)):

| Failure | Status | `code` |
|---|---|---|
| Reference does not match the grammar | 422 | `request.invalid` |
| Repository could not be fetched | 502 | `method.fetch_failed` |
| `@<tag>` is not a tag of the repository, or no package matches the address | 404 | `method.not_found` |
| More than one package matches | 422 | `method.ambiguous` |
| Package exceeds the fetched-package ceilings, or contains a symlink (file or directory) | 422 | `method.package_invalid` |
| Clone of the repository is larger than the whole clone cache may hold (`reason` `repository_too_large`, with the `limit` in bytes); it is stopped as it downloads | 422 | `method.package_invalid` |
| A [work policy plugin](../under-the-hood/work-policy-plugins.md) refuses the fetch, saying why and what to change | 422 | `pipelex.deployment.work_refused` |
| Package declares Python structure classes | 422 | `pipelex.deployment.python_structures_refused` |
| A package it calls, fetched by the server, differs from the tree digest its `methods.lock` records | 422 | `security.integrity_mismatch` |
| Package ships `.py` on a non-sandbox deployment | 501 | `pipelex.deployment.custom_code_requires_sandbox` |

**Fetching off the event loop.** A fetch, the `git ls-remote`, the clone on a cache miss and the reads of the package out of the clone, runs in a pool of worker threads of its own, never on the server's event loop, so a slow or large repository holds up no other request, `/health` included. The pool runs at most four fetches at once in a process; a request that finds every thread busy waits for one to free, without holding up anything else meanwhile. That bound is also the bound on the clones a process stages at once.

**Each caller's share, and a deadline.** One caller may have at most `MAX_METHOD_FETCHES_PER_CALLER` fetches (64 by default) running or waiting for a thread at once in a process; a request past them is answered with a `429` `runtime.unavailable`, while other callers' requests are still served. The caller is the one the authentication mode binds: a JWT's `user_id`, or the `X-User-Id` a trusted proxy forwards; a deployment that binds no identity (`AUTH_MODE=none` without trusted forwarded identity, or `api_key`) counts every request as the one caller. A request waits at most `METHOD_FETCH_DEADLINE_SECONDS` (300 by default) for its whole fetch, its wait for a thread included, and is then answered with a `503` `runtime.unavailable`; a fetch still waiting for a thread is withdrawn, and one a thread already runs ends within the timeouts of its own git commands. Both answers invite sending the request again after a while.

**The clone cache.** Fetched repositories are cached on local disk **keyed by resolved commit SHA** — never by tag. Each request first resolves the reference to its current SHA with a cheap `git ls-remote` (no clone); a cached SHA is reused, a new one (a moved tag, an advanced HEAD) triggers a fresh clone. The cache is per server instance and bounded by count, total bytes, and age: each install evicts the entries the bounds leave no room for, an entry larger than the byte bound by itself first, then oldest first, and the process applies its bounds once to the entries it finds when it first uses the cache. A clone is measured before it is installed, and one larger than the whole byte bound by itself is refused with a `422` `method.package_invalid` whose `reason` is `repository_too_large` and whose `limit` is the bound in bytes, the operator's `diagnostics` naming the clone's size; nothing of it is kept. The clone itself is bounded only by its two-minute timeout while it runs, which the bound on concurrent fetches keeps to a few at once. A clone a request is still reading is never evicted: the lookup or the install pins it, under the cache's lock, a lock file in the cache directory that every worker process sharing `METHOD_CACHE_DIR` respects, and the eviction spares every pinned clone, whichever process pinned it, so several worker processes can share one cache. The request then locates and reads its package off that lock, so one package being read holds up no other request, and it releases the pin when it has read what the run needs; a pin left by a process that ended is released with it. An eviction that had to spare a pinned clone to stay over the bounds runs again when the last pin is released. The cache lives in `METHOD_CACHE_DIR`, or by default in a directory under the system's temp directory that the server creates private to its user; a default directory that is a link, belongs to another user or that others can write is refused with a `500` `runtime.misconfigured` naming `METHOD_CACHE_DIR` ([Configuration](configuration.md)).

**Environment knobs.** The fetches: `MAX_METHOD_FETCHES_PER_CALLER` (default 64) and `METHOD_FETCH_DEADLINE_SECONDS` (default 300). The cache: `MAX_METHOD_CACHE_CLONES` (default 64), `MAX_METHOD_CACHE_TOTAL_KIB` (default 512 MiB), `MAX_METHOD_CACHE_AGE_HOURS` (default 24), `METHOD_CACHE_DIR` (default: a fixed directory under the system temp dir). The fetch itself is bounded by the pipelex runtime's fetched-package ceilings: `PIPELEX_MAX_FETCHED_PACKAGE_FILES` (default 256), `PIPELEX_MAX_FETCHED_PACKAGE_TOTAL_KIB` (default 8 MiB), `PIPELEX_MAX_FETCHED_PACKAGE_MATCH_STEPS` (default 5,000,000), and the manifest-scan bounds `PIPELEX_MAX_SCANNED_MANIFESTS` (default 100 manifests considered per fetched repository) and `PIPELEX_MAX_MANIFEST_FILE_KIB` (default 256 KiB per `METHODS.toml` read during package location). All are read once at process start.

`method_ref` also selects the method on the tooling routes: on [`POST /v1/validate`](pipe-validate.md), [`/resolve` and `/codegen`](codegen.md#selecting-the-method) and [`/pipe-io`](pipe-io.md), which read the fetched package's tree as a run does (address form resolved; on the crate routes the registry form is a `422` `request.unsupported`).

---

## Host-supplied run context: `storage_scope` and `analytics_groups`

Both `/execute` and `/start` accept optional fields that describe the run's tenancy rather than its method: `storage_scope`, `read_scope` and `analytics_groups`. All are **Pipelex-API extensions**, and all are **data the host computes**, which is why they ride in the body: the caller's *identity* arrives separately, on the trusted `X-User-Id` header or the bearer token (see [Authentication](index.md#authentication)), because it is something a proxy vouches for rather than something the caller chooses. The runtime carries them opaquely and never reads a value by name, so it has no notion of what an organization or a tenant is.

```json
{
  "pipe_code": "your_pipeline_code",
  "inputs": { "input_name": "..." },
  "storage_scope": "org_acme/method_42/run_7",
  "read_scope": "org_acme",
  "analytics_groups": { "organization": "org_acme" }
}
```

**`storage_scope`** is the prefix every object the run writes lands under: one to four path-safe segments, onto which the runtime composes its own leaves (`assets/`, `generated/`, `results/`, `payloads/`). One kind of object is the exception: a conversion the runtime keeps of a stored input, an Office file's PDF or a recording converted for a transcription model, is written beside that input, under the key the input's own key names, so every run reading the same input reuses it. That key lies under the read scope, which the input already passed, so it never leaves the caller's tenant (see [Office File Conversion](../features/office-file-conversion.md) and [Audio Conversion](../features/audio-conversion.md)). Omit it and the run is scoped to the caller's own id, which is right for a single-tenant deployment and wrong for a multi-tenant one: a host serving many tenants must send it. Each segment is one or more characters from `A-Za-z0-9_-`, so an empty segment, a leading or trailing slash, a `.` or `..`, or a fifth segment is refused with a `422` `request.invalid` naming the field `storage_scope`.

**`read_scope`** bounds what the run may read: every `pipelex-storage://` key the run reads, whether an input, a URL a pipe builds or an image it shows a model, must lie under it, and a scoped run reads no local path at all. It follows the segment rule of `storage_scope` with one segment fewer, one to three path-safe segments, and the storage scope must be the read scope or lie under it, since a run reads back what it writes: `org_acme` covers `org_acme/method_42/run_7`, and `org_acme/ws_1` covers `org_acme/ws_1/method_42/run_7`, while `org_other` and `org_acme/ws_2` do not. Omit it and the run is scoped to the caller's own id when the deployment identifies its callers, which is also where their writes land by default, and unscoped when the deployment is single-tenant. A host serving many tenants must send it: a host that sends its own `storage_scope` but no `read_scope` is refused, since that storage scope lies under no caller's id. A malformed read scope, a storage scope outside it, or the local storage scope `local` beside one is a `422` `request.invalid` naming the field `read_scope`, answered before any method is fetched or library loaded. **On a `jwt` deployment the read scope is bound to the caller**: the caller reaches the runner with its own token rather than through a trusted host, so a read scope it sends must be its token's `user_id` or lie under it, else the request is a `403` `auth.forbidden` whose `requirement` is `read_scope_under_caller`, answered before anything is read. Every route taking a `read_scope` applies the same rule (`/v1/validate`, `/v1/resolve`, `/v1/codegen`, `/v1/pipe-io` and `POST /v1/blobs/missing` too), and since the storage scope must lie under the read scope, a `jwt` caller writes only under its own id as well. With `AUTH_MODE=none` and the shared `api_key`, the caller is a trusted host or a single tenant, and the scope it sends is taken as it is. A read the scope does not allow is refused when the run makes it, as the security refusal `security.input_url_refused`, which says where the URL sat without quoting it. On `/execute` it is a `422`. On `/start`, which shapes no input, it is a run that ends `FAILED` with that error in its webhooks, whether an input breaks the rule or a pipe reaches for the URL during the run.

**`analytics_groups`** names the entities the run's telemetry belongs to, as a mapping of group type to group key. The runtime carries it on the run as its opaque `extras` and stamps it on every span of the run as the attribute `pipelex.run.extras`, so every OpenTelemetry exporter receives it, and the deployment's own PostHog stream, when `telemetry.toml` sets `mode = "identified"`, attaches it to each capture as PostHog groups. That is what lets a generation made for one of your customers appear inside that customer's organization instead of under one identity for the whole deployment. The rules are the runtime's own, imported rather than restated here:

- A **group type** (a key of the mapping) is lowercase snake_case starting with a letter, at most 32 characters, such as `organization`.
- A **group key** (a value) is 1 to 128 characters from `A-Za-z0-9_-`. Whitespace, control characters and separators are refused, because the key is quoted into log lines and capture payloads.
- The mapping holds **at most five** entries, since a telemetry backend registers only a small fixed number of group types per project.
- It is **optional**. Omitting it, sending `null` or sending `{}` all mean the run belongs to no group, which misattributes nothing.

A mapping outside these rules is refused with a `422` `request.invalid` naming the field `analytics_groups`, or a path into it, before any method is fetched or any library loaded. A body that fails on more than one of the extension fields at once carries one `request.invalid` item per refused field in its `errors`.

The caller's id is the run's person on that same stream, with one exception: a deployment with no user model attributes every run to the literal `single-tenant`, which the runtime declines as a person and replaces with the `user_id` configured in `telemetry.toml`. The groups do not depend on it, so a single-tenant deployment that sends `analytics_groups` still has them on every capture.

## Run telemetry fields

Both `/execute` and `/start` also accept optional **Pipelex-API extensions** that a host sets for the run's telemetry, beside `analytics_groups`:

```json
{
  "mthds_contents": ["..."],
  "method_key": "invoice_extractor",
  "capture_pipe_codes": false
}
```

**`method_key`** is your own key of the stored method this run belongs to, sent beside the run's source. This server never resolves it into a method, which is why it is a key of your own rather than a selector: the run is still the source it sends. The runtime keeps it as the run's method id, stamps it on every span as `pipelex.run.method_id`, which the PostHog stream sends as the `method_id` property, and uses it as the method's identity behind each pipe's stable identifier (see [Telemetry](../setup/telemetry.md#stable-pipe-identifiers)). It is 1 to 128 ASCII letters, digits, `_` or `-`; anything else is a `422` `request.invalid` naming the field `method_key`. A run started by `method_ref` that carries no `method_key` uses the package's address as its method's identity.

**`capture_pipe_codes`** says whether this run's telemetry may carry its pipe codes and output class names, overriding the deployment's `custom_posthog.tracing.capture.pipe_codes` for this run alone. `true` sends the real values in the span and trace names and in the `pipe_code` and `output_class_name` properties; `false` sends the redaction marker. The value travels with the run to every process that runs a part of it, so a worker's activities honour it too. Omit it, or send `null`, to keep the deployment's setting.

---

## Declared item count: `max_declared_item_count`

A method declares a fixed number of items for one slot with `Concept[N]` on an input or an output, or with a controller step's `nb_output = N`. The server holds each of those counts to a maximum when it loads the method, because a dry run builds one mock item per declared item. Without the field, the maximum is the deployment's `[interpreter.method_limits] max_declared_item_count`, 1,000 by default (see [Library Configuration](../configuration/config-technical/library-config.md#how-many-items-a-method-may-declare)). With it, the request states its own:

```json
{
  "pipe_code": "summarize_reviews",
  "max_declared_item_count": 500
}
```

A method declaring more items for one slot than the maximum in force is refused with a `422` [`pipelex.deployment.declared_count_over_limit`](../errors/pipelex/deployment/declared_count_over_limit.md), whose parameters name the `slot`, the `count` and the `limit`, before the run starts. The run's own `output_multiplicity` is held to the same maximum: an integer above it is refused with the same `422`, its `slot` naming the run's output, before the run starts, since a live run would ask a model for that many items. An integer below 1 is refused with a `422` `request.invalid`. The maximum travels with the run to every process that runs a part of it, so a worker's dry-run mock builders hold the request's maximum rather than their own deployment's. Whatever the maximum, an in-process dry run builds at most the deployment's `max_dry_run_mock_items` mock items in all, its mock inputs and its pipes together, past which it is refused with [`pipelex.deployment.dry_run_mock_budget_exceeded`](../errors/pipelex/deployment/dry_run_mock_budget_exceeded.md), a mock object counting one item for itself and one for every object nested in it, and more for an object with more than 20 fields. It also builds at most the deployment's `max_dry_run_mock_text_characters` characters of the mock texts filled to a field's constraints, such as a `min_length`, past which it is refused with [`pipelex.deployment.dry_run_mock_text_budget_exceeded`](../errors/pipelex/deployment/dry_run_mock_text_budget_exceeded.md). Live or dry, a run starts at most the deployment's `[interpreter.pipe_run] max_pipe_runs` pipe runs in all (see [Pipe Run Configuration](../configuration/config-practical/pipe-run-config.md#pipe-run-budget)), and the pipe run that would pass it is refused before it starts with a `422` [`pipelex.deployment.pipe_run_budget_exceeded`](../errors/pipelex/deployment/pipe_run_budget_exceeded.md), whose parameters name the `pipe` and the `budget`.

The value must be a JSON integer, never a boolean or a string such as `"500"`, from 1 to the deployment's `[interpreter.method_limits] max_declared_item_count_ceiling`, 1,000 by default; any other is a `422` `request.invalid` naming the field. The field only raises the maximum, never lowers it: the maximum in force is the larger of the request's and the deployment's `max_declared_item_count`, so a value below the deployment's is accepted and changes nothing, and a method from the host's own library directories is never refused for what a request states. It raises the maximum only as far as the ceiling allows: the field arrives in the request's JSON, so by default no caller can raise its own limit. A deployment behind a trusted front that sets each request's maximum itself, such as a multi-tenant host sending the maximum of the caller's plan, raises the ceiling to the highest maximum that front sends. Omit the field, or send `null`, to keep the deployment's maximum. The same field is taken by [`/v1/validate`](pipe-validate.md) and by the method routes `/v1/resolve`, `/v1/codegen` and `/v1/pipe-io`.

## Template bindings: `template_bindings`

A `PipeDocGen` step may name a [template role](../building-methods/pipes/pipe-operators/PipeDocGen.md#a-template-the-host-binds-to-a-role), such as `letterhead`, rather than a file, so the host running the method chooses the file for each run: a multi-tenant host binds each organization's own letterhead, and one method prints every organization's documents on its own brand. `template_bindings` is that choice, a **Pipelex-API extension** the host computes, on both `/execute` and `/start`:

```json
{
  "mthds_contents": ["..."],
  "read_scope": "org_acme",
  "template_bindings": [
    { "role_key": "letterhead", "format": "docx", "sha256": "9f2c…" }
  ]
}
```

Each binding names a role, `role_key`, matched against a step's role by their fold (Unicode NFKC, then case folded, then trimmed), 1 to 128 characters with no control character; the file's `format`, `docx`, `xlsx` or `pptx`; and the file's `sha256`, 64 lowercase hexadecimal digits. A binding applies to the steps naming its role in its format, at most one file per role and format, and at most 64 bindings; anything else is a `422` `request.invalid` naming the field `template_bindings`, or a path into it.

**The file is read by its hash, under the run's read scope.** The server reads a bound file through its method file store: from the files of the method it loaded, and otherwise from the blobs of the run's `read_scope`, the store [`POST /v1/blobs/missing`](#sending-files-by-hash) fills, so the host uploads the file there before the run; a deployment that identifies no caller runs a request sending no `read_scope` unscoped, and reads its bound files from the blobs that route keeps for it, under `single-tenant`. A deployment whose orchestrator claims the method file store, such as the hosted plane's workers, reads it from that store instead.

**The file must be among the caller's own blobs.** Before the method is fetched, each binding's file is looked up among the blobs of the run's scope, those `POST /v1/blobs/missing` reports on: a hash they do not hold is a `422` `request.blobs_missing` whose `missing_blobs` parameter lists it, as a hash entry of a method tree is, so the host uploads it and sends the request again. A binding therefore never reaches a file another caller sent.

**A file that does not fit never fails the run.** Before any step starts, each bound file is checked against every step naming its role with the step's engine's template checker, and must also read every field the step's own `template_file` reads, or every input of a step with none (see [A template the host binds to a role](../building-methods/pipes/pipe-operators/PipeDocGen.md#a-template-the-host-binds-to-a-role)). A step prints on a file that fits, and on its own `template_file` or its auto-layout when the file does not fit, does not read the step's fields, is not of the step's format or cannot be read, with a warning logged with the run; a run binding nothing to a role prints on the fallback silently. The step's execution data records the file printed, or the fallback taken and why. The runtime carries the bindings with the run to every process that runs a part of it, and never reads a binding's meaning: what a role is, and whose file it binds, is the host's.

## Input Format: PipelineInputs

The `inputs` field accepts several shapes. Pipelex picks how to interpret each value from its structure — pass a string to a `Text` input and you get `TextContent`, pass a dict with `concept` and `content` keys and you get explicit concept resolution, etc. The cases below enumerate every supported form.

**The request body is plain JSON.** The Python objects in Cases 1.3 to 1.5, and the `DictStuff` instances further down, are what a Python caller writes; a Python client of this API serializes each one to plain JSON before sending it, and the server never rebuilds a Python class from the request. The class name does not travel, so each value is read against the entry pipe's declared input. A structured object (Case 1.3) arrives as its fields and a list of them (Case 1.4) as a list of those, and both are read as intended; a `DictStuff` arrives as the Case 2 envelope. A `ListContent` wrapper (Case 1.5) arrives as `{"items": [...]}`, which the server reads as one item rather than a list, and a native `TextContent` arrives as `{"text": ...}`, which a `Text` input refuses: over HTTP, send the bare list of items or strings instead, or the `{"concept": ..., "content": [...]}` envelope of Cases 2.2, 2.4 and 2.6. A body carrying a `__class__` or `__module__` key, or a key starting with `__kajson`, in any object at any depth is refused with a `422` `pipelex.security.reserved_key` (see [Error Responses](error-responses.md#status-codes)).

### How Input Formatting Works

**Case 1: Direct Content** - Provide the value directly (simplest)

- 1.1: String → `"my text"`
- 1.2: List of strings → `["text1", "text2"]`
- 1.3: StructuredContent object → `MyClass(arg1="value")`
- 1.4: List of StuffContent objects → `[MyClass(...), MyClass(...)]`
- 1.5: ListContent of StuffContent objects → `ListContent(items=[MyClass(...), MyClass(...)])`

**Note:** Cases 1.3 and 1.5 are at the same level - both handle content types that inherit from `StuffContent`, but for different purposes (custom classes vs. list wrappers).

**Case 2: Explicit Format** - Use `{"concept": "...", "content": "..."}` for control (plain dict or DictStuff instance)

- 2.1: String with concept → `{"concept": "Text", "content": "my text"}`
- 2.2: List of strings with concept → `{"concept": "Text", "content": ["text1", "text2"]}`
- 2.3: StructuredContent object with concept → `{"concept": "Invoice", "content": InvoiceObject}`
- 2.4: List of StructuredContent objects with concept → `{"concept": "Invoice", "content": [...]}`
- 2.5: Dictionary (structured data) → `{"concept": "Invoice", "content": {"field": "value"}}`
- 2.6: List of dictionaries → `{"concept": "Invoice", "content": [{...}, {...}]}`
- 2.7: File / document URL → `{"concept": "Document", "content": {"url": "https://…/file.pdf"}}`

**Pro Tip:** For **text inputs specifically**, skip the verbose format. Just provide the string directly: `"text": "Hello"` instead of `"text": {"concept": "Text", "content": "Hello"}`

---

## Case 1: Direct Content Format

When you provide content directly (without the `concept` key), Pipelex intelligently infers the type.

### 1.1: Simple String (Text)

The simplest case - just provide a string directly:

```json
{
  "inputs": {
    "my_text": "my text"
  }
}
```

**Result:** At a `Text` input, automatically becomes `TextContent` with concept `native.Text`

The input's declaration decides the reading for two native concepts. At an `Anything` input, the string becomes a `native.Anything` value holding the text, and a number, a boolean or an object is taken the same way, as a value of its own kind; a date sent as a string is read as text. An `Anything` input refuses `null` and a list, both with a `422`: a list is taken only by an `Anything[]` input, whose items are such values and can be neither `null` nor a list themselves. At a `JSON` input, a string is refused: a `JSON` input reads a JSON object literally, and a `JSON[]` input a list of objects. `NaN` and the infinities are refused at `Number`, `JSON` and `Anything` inputs, since JSON cannot carry them.

### 1.2: List of Strings (Text List)

Provide multiple text items as a list:

```json
{
  "inputs": {
    "my_texts": ["my text1", "my text2", "my text3"]
  }
}
```

**Result:** Becomes a `ListContent` containing multiple `TextContent` items

**Note:** The concept must be compatible with `native.Text` or an error will be raised. The one exception is an `Anything[]` input, where the list keeps the `native.Anything` concept and holds each string as text.

### 1.3: StructuredContent Object

Provide a structured object directly (for Python clients):

```python
# Python client example
from my_project.domain.domain_struct import MyConcept, MySubClass

inputs = {
    "invoice_data": MyConcept(arg1="arg1", arg2=1, arg3=MySubClass(arg4="arg4")),
}
```

**What is StructuredContent?**

- `StructuredContent` is the base class for user-defined data structures in Pipelex
- You create your own classes by inheriting from `StructuredContent`
- These classes are defined in your project's Python files
- Learn more: [Python StructuredContent Classes](https://docs.pipelex.com/pages/build-reliable-ai-workflows-with-pipelex/define_your_concepts/#3-python-structuredcontent-classes)

**Concept Resolution** (in-process calls only, where the object itself reaches the runtime; over HTTP the class name does not travel, and the declared input decides):

- The system searches all available domains for a concept matching the class name
- If multiple concepts with the same name exist in different domains → **Error**: Must specify domain
- If no concept is found → **Error**

### 1.4: List of StuffContent Objects

Provide multiple content objects in a plain Python list:

```python
# Python client example
inputs = {
    "invoice_list": [
        MyConcept(arg1="arg1", arg2=1, arg3=MySubClass(arg4="arg4")),
        MyConcept(arg1="arg1_2", arg2=2, arg3=MySubClass(arg4="arg4_2")),
    ],
}
```

**What it accepts:**

- Lists of `StructuredContent` objects (user-defined classes)
- Lists of native content objects (`TextContent`, `ImageContent`, etc.), in in-process calls only (over HTTP, see the plain-JSON note above)

**Requirements:**

- All items must be of the same type
- Concept resolution follows the same rules as 1.3
- Creates a new `ListContent` wrapper internally

### 1.5: ListContent of StuffContent Objects

Provide an existing `ListContent` wrapper object (in-process Python calls only; over HTTP, send the bare list of items, as the plain-JSON note above explains):

```python
# Python client example
from pipelex.core.stuffs.list_content import ListContent

inputs = {
    "invoice_list": ListContent(
        items=[
            MyConcept(arg1="arg1", arg2=1, arg3=MySubClass(arg4="arg4")),
            MyConcept(arg1="arg1_2", arg2=2, arg3=MySubClass(arg4="arg4_2")),
        ]
    ),
}
```

**Key Difference from Case 1.4:**

- Case 1.4: Plain Python list `[item1, item2]` → **Creates** a new `ListContent` wrapper
- Case 1.5: Already wrapped `ListContent(items=[item1, item2])` → **Uses** the wrapper directly

**Why Case 1.5 is Separate from Case 1.3:**

- `StructuredContent` and `ListContent` are **sibling classes** (both inherit from `StuffContent`)
- Case 1.3 handles user-defined structured data classes
- Case 1.5 handles list container wrappers
- They're at the same inheritance level, not parent-child

**Requirements:**

- All items within the `ListContent` must be `StuffContent` objects (this includes both `StructuredContent` and native content like `TextContent`, `ImageContent`)
- All items must be of the same type
- The `ListContent` cannot be empty
- Concept is inferred from the first item's class name (not from "ListContent")

**Use Case:** This format is useful when you already have data wrapped in a `ListContent` object from a previous pipeline execution or when working with Pipelex's internal data structures.

---

## Case 2: Explicit Format (Concept and Content)

Use the explicit format `{"concept": "...", "content": "..."}` when you need precise control over concept selection or when working with domain-specific concepts.

### 2.1: Explicit String Input

```json
{
  "inputs": {
    "text": {
      "concept": "Text",
      "content": "my text"
    }
  }
}
```

**Concept Options:**

- `"Text"` or `"native.Text"` for native text
- Any custom concept that is strictly compatible with `native.Text`

### 2.2: Explicit List of Strings

```json
{
  "inputs": {
    "documents": {
      "concept": "Text",
      "content": ["text1", "text2", "text3"]
    }
  }
}
```

**Result:** `ListContent` with multiple `TextContent` items

### 2.3: Structured Object with Concept

```json
{
  "inputs": {
    "invoice_data": {
      "concept": "Invoice",
      "content": {
        "invoice_number": "INV-001",
        "amount": 1250.00,
        "date": "2025-10-20"
      }
    }
  }
}
```

**Concept Resolution with Search Domains:**

When you specify a concept name without a domain prefix:

- ✅ If the concept exists in only one domain → Automatically found
- ❌ If the concept exists in multiple domains → **Error**: "Multiple concepts found. Please specify domain as 'domain.Concept'"
- ❌ If the concept doesn't exist → **Error**: "Concept not found"

**Using Domain Prefix:**
```json
{
  "concept": "accounting.Invoice"
}
```

This explicitly tells Pipelex to use the `Invoice` concept from the `accounting` domain.

### 2.4: List of Structured Objects

```json
{
  "inputs": {
    "invoices": {
      "concept": "Invoice",
      "content": [
        {
          "invoice_number": "INV-001",
          "amount": 1250.00
        },
        {
          "invoice_number": "INV-002",
          "amount": 890.00
        }
      ]
    }
  }
}
```

**Result:** `ListContent` with multiple structured content items

### 2.5: Dictionary Content

Provide structured data as a dictionary:

```json
{
  "inputs": {
    "person": {
      "concept": "PersonInfo",
      "content": {
        "arg1": "something",
        "arg2": 1,
        "arg3": {
          "arg4": "something else"
        }
      }
    }
  }
}
```

The system will:
1. Find the concept structure (with domain resolution as explained above)
2. Validate the dictionary against the concept's structure
3. Create the appropriate content object

### 2.6: List of Dictionaries

```json
{
  "inputs": {
    "people": {
      "concept": "PersonInfo",
      "content": [
        {
          "arg1": "something",
          "arg2": 1,
          "arg3": {"arg4": "something else"}
        },
        {
          "arg1": "something else",
          "arg2": 2,
          "arg3": {"arg4": "something else else"}
        }
      ]
    }
  }
}
```

### 2.7: File / Document Input

For pipes whose inputs declare `Document`, `Image`, or `PDF` (any URL-bearing native concept), provide a `url` inside `content`. The URL can be public HTTP(S), a `pipelex-storage://` URI, or a base64 data URL.

```json
{
  "inputs": {
    "cv": {
      "concept": "Document",
      "content": { "url": "https://example.com/resume.pdf" }
    },
    "headshot": {
      "concept": "Image",
      "content": { "url": "https://example.com/photo.jpg" }
    }
  }
}
```

**Optional fields on `Document` content:**

- `mime_type` (string) — e.g. `"application/pdf"`. Inferred from the URL when omitted.
- `filename` (string) — the original filename. Auto-extracted from local-file URLs.
- `title` (string) — display title for the document.
- `snippet` (string) — text excerpt or description.
- `public_url` (string) — public HTTPS URL when `url` is a private/storage URI.

If you pass `Document` content as a list (`[{"url": "…"}, {"url": "…"}]`), Pipelex wraps it in a `ListContent` automatically — same rules as Case 2.4.

### Using DictStuff Instances (Python Clients Only)

For Python clients, you can also pass `DictStuff` instances instead of plain dicts. `DictStuff` is a Pydantic model with the same structure as the explicit format.

```python
from pathlib import Path

from pipelex.core.stuffs.stuff import DictStuff
from pipelex_sdk.client import PipelexAPIClient

client = PipelexAPIClient(api_key="YOUR_API_KEY")
method_folder = Path("my_method")

# Using DictStuff instance with dict content
response = await client.start_and_wait(
    pipe_code="process_invoice",
    tree=method_folder,
    inputs={
        "invoice": DictStuff(
            concept="accounting.Invoice",
            content={
                "invoice_number": "INV-001",
                "amount": 1250.00,
                "date": "2025-10-20",
            },
        ),
    },
)

# Using DictStuff instance with list of dicts content
response = await client.start_and_wait(
    pipe_code="process_invoices",
    tree=method_folder,
    inputs={
        "invoices": DictStuff(
            concept="accounting.Invoice",
            content=[
                {"invoice_number": "INV-001", "amount": 1250.00},
                {"invoice_number": "INV-002", "amount": 890.00},
            ],
        ),
    },
)

# Using DictStuff instance with list of strings (for Text concept)
response = await client.start_and_wait(
    pipe_code="analyze_texts",
    tree=method_folder,
    inputs={
        "documents": DictStuff(
            concept="Text",
            content=["document 1", "document 2", "document 3"],
        ),
    },
)
```

**DictStuff Structure:**

- `concept` (str): The concept code (with optional domain prefix)
- `content` (dict[str, Any] | list[Any]): The actual data content

**Content Types:**

- **Dictionary**: Single structured object → Creates a single Stuff
- **List of dicts**: Multiple structured objects → Creates ListContent with validated items
- **List of strings** (for Text-compatible concepts): Creates ListContent of TextContent

**Note:** `DictStuff` instances are automatically converted to plain dicts and processed through the standard Case 2 logic.

---

## Search Domains Explained

When you reference a concept by name (like `"Invoice"` or `"PersonInfo"`), Pipelex needs to find it in your loaded domains.

### Automatic Search

```json
{
  "concept": "Invoice"
}
```

**What happens:**
1. Pipelex searches all available domains for a concept named `"Invoice"`
2. If found in **exactly one domain** → ✅ Uses that concept
3. If found in **multiple domains** → ❌ Error: "Ambiguous concept: Found 'Invoice' in domains: accounting, billing. Use 'domain.Invoice' format."
4. If **not found** → ❌ Error: "Concept 'Invoice' not found in any domain"

### Explicit Domain Specification

To avoid ambiguity, specify the domain explicitly:

```json
{
  "concept": "accounting.Invoice"
}
```

**Format:** `"domain_name.ConceptName"`

This tells Pipelex exactly which concept to use, bypassing the search.

### Best Practices

- Use simple names (`"Invoice"`) when you have unique concept names across domains
- Use domain-prefixed names (`"accounting.Invoice"`) when:
  - You have concepts with the same name in different domains
  - You want to be explicit about which concept to use
  - You're building APIs that need to be unambiguous

---

## Multiple Input Combinations

Combine different input types in a single request:

```json
{
  "inputs": {
    "text": "Analyze this contract for risks.",
    "category": {
      "concept": "Category",
      "content": {"name": "legal", "priority": "high"}
    },
    "options": ["option1", "option2", "option3"],
    "invoice": {
      "concept": "accounting.Invoice",
      "content": {
        "invoice_number": "INV-001",
        "amount": 1250.00
      }
    }
  }
}
```

In this example:

- `text` uses direct string format (Case 1.1)
- `category` uses explicit format with structured content (Case 2.5)
- `options` uses direct list format (Case 1.2)
- `invoice` uses explicit format with domain prefix and structured content (Case 2.5)

---



