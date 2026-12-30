---
title: "Orchestrator Plugins"
description: "How Pipelex dispatches a pipe run by orchestration mode through the orchestrator seam, the Orchestrator SPI a host-runtime plugin compiles against, and how our external Temporal plugin rides it."
---

# Orchestrator Plugins

A pipe a host runtime invokes through the runtime bridge runs along **two orthogonal axes**:

- **`orchestration_mode`** — *which* orchestrator runs the pipe. An **open string token**, not a closed enum: core owns only `"direct"` (in-process); every other token is contributed by the plugin that owns its orchestrator — [`"temporal"`](https://pipelex.com/products#temporal) (durable, on a Temporal worker fleet) by our Temporal plugin, [`"mistral-workflows"`](https://pipelex.com/products#mistral-workflows) (decomposed into Mistral Workflows primitives) by our Mistral Workflows plugin. Neither is built into the source-available `pipelex` core: both ship as external, closed-source host-runtime backends, distributed privately rather than on PyPI as part of Pipelex's [workflow-orchestration offer](https://pipelex.com/products#durable-execution).
- **`delivery`** — *whether the caller waits*. A **closed** core `DeliveryMode` enum (`BLOCKING` / `FIRE_AND_FORGET`) on the wire input, set by the endpoint, never received from a caller. On the SPI it is expressed as *which method* the endpoint calls — `execute` (blocking) or `start` (fire-and-forget) — so each return type is truthful on its own; `supports_fire_and_forget` advertises whether an orchestrator can do genuine async.

An **orchestrator** is what knows how to run a pipe under one token. Core names no orchestrator by import or by string. The bridge resolves the orchestrator for the requested token from a registry (keyed by the token `str`) and calls its `execute` — `"direct"` is contributed by a core plugin, `"temporal"` by our Temporal plugin, `"mistral-workflows"` by our external Mistral Workflows plugin. A lookup miss raises a generic `MissingOrchestratorError` that names no orchestrator. This page documents that seam, the **Orchestrator SPI** a host-runtime plugin compiles against, and how the Temporal plugin is wired.

---

## The seam in one view

```
<host-side bridge entry>(input_payload)       # not open core
  → build the PipeJob (boundary decode + library scope + trace_context)   # BLOCKING only
  → orchestrator = get_orchestrator_registry().get_optional(mode=orchestration_mode)
  → if orchestrator is None: raise MissingOrchestratorError(mode)   # generic, names no orchestrator
  → return await orchestrator.execute(pipe_job=..., delivery_assignment=...)
  # FIRE_AND_FORGET loads nothing: orchestrator.start(order=..., method=..., delivery_assignment=...)
```

The registry is built once at boot from whatever the discovered plugins contributed (`build_registrar` → `OrchestratorRegistry` on the hub). There is no `match orchestration_mode:` anywhere in the bridge — the token set is open, so validation is the registry lookup itself; adding a mode's behavior means registering an orchestrator for its token, nothing in core changes.

The *port* — `OrchestratorProtocol` and its registry — is kernel-layer, and the registry is set on the `RuntimeHub`. An orchestrator *adapter* is not: constructing one names the method interpreter, so the built-in `direct` one lives in `pipelex/interpreter_plugins/` rather than beside the inference plugins. An out-of-tree plugin makes the same split explicit instead of by directory: it declares its layer through the entry-point group it publishes under, and an orchestrator plugin therefore belongs in `pipelex.plugins.interpreter` ([below](#authoring-an-out-of-tree-orchestrator-plugin)). See [Hub layering](../contribute/hub-layering.md#where-the-built-in-plugins-split).

!!! note "Open seam, closed host-side entry"
    Pipelex's own host-side entry — the bridge entry point and `PipeJob` builder, plus the dispatch primitives that decode the boundary payload, scope the per-call library, and deliver results — is **not part of open core**: it backs a Pipelex [commercial capability](https://pipelex.com/products#durable-execution). What stays **open** is the seam you extend to run pipes on an orchestrator of your own: the orchestrator registry, `OrchestratorProtocol`, and the `pipelex.runtime_bridge` modules listed in [The Orchestrator SPI](#the-orchestrator-spi) below.

---

## The orchestrator contract

An orchestrator satisfies `OrchestratorProtocol` (`pipelex/plugins/orchestrator_registry.py`):

```python
class OrchestratorProtocol(Protocol):
    supports_fire_and_forget: bool

    async def execute(self, *, pipe_job: PipeJob, delivery_assignment: DeliveryAssignment | None) -> PipelexPipeRunOutput: ...

    async def start(
        self, *, order: PipeRunOrder, method: OrderedMethod, delivery_assignment: DeliveryAssignment | None
    ) -> PipelexPipeDispatchAck: ...
```

The delivery axis is split into two methods so each return type is truthful on its own. `execute` is the BLOCKING arm: it awaits completion and returns the completed-run `PipelexPipeRunOutput` — which always carries a main stuff (`main_stuff_name` is required, no "not finished yet" escape hatch). `start` is the FIRE_AND_FORGET arm: it genuinely enqueues the job and returns a `PipelexPipeDispatchAck` (`pipeline_run_id` + `workflow_id`, nothing more — nothing has run yet). `supports_fire_and_forget` is the capability a runner reads *before* dispatch — `/start` rejects honestly (4xx) when the resolved mode cannot do genuine async, instead of silently running blocking and acking; an orchestrator that cannot (like core's DIRECT) implements `start` by raising, unreachable behind that gate.

### `start` takes an order, and the worker alone loads the method

`execute` receives a built `PipeJob`, since the synchronous `/execute` runs the job and its process is the worker. `start` receives none: the runner's `/start` loads nothing, so that a burst of starts never holds the runner on method loads. It hands the orchestrator two values (`pipelex/pipeline/pipe_run_order.py`), a signature of plugin API version 19, so an orchestrator targeting an earlier version is refused at discovery:

- a `PipeRunOrder`, a JSON-safe pydantic model that crosses to the worker as it is: the run's id (the caller's, or one the runner minted), the `pipe_code` the caller named or `None` for the method's entry pipe, the raw `inputs` as the caller sent them, the output settings, the requested `pipe_run_mode`, and the run's metadata (`user_id`, `storage_scope`, `read_scope`, `extras`, `method_id`, `method_address`, `capture_pipe_codes`, `max_declared_item_count`, `template_bindings`, `request_id`), plus `validated_runtime_version`, the runtime version the host's validation stamp vouches for. The runner built it through `make_pipe_run_order` (`pipelex/pipeline/pipeline_run_setup.py`), which makes the checks a run's setup makes before it registers anything (`validate_run_parameters`), so a malformed request is still refused synchronously, and refuses with `pipelex.run.already_exists` a run id the same caller's run in flight in the runner's process still holds;
- an `OrderedMethod`, local to the runner's process: the directory the method's tree was written into, held as written (`pipelex.libraries.written_trees`), with its methods directories, or the content strings with the files submitted beside them.

The orchestrator hands the method to the process that runs the run before its `start` returns, since the runner removes the directory once it does: a tree by its digest through the store its workers read, as a worker-dispatched validation hands its trees over, and content strings and submitted files carried or stored likewise. That process rebuilds an `OrderedMethod` naming its own copy and sets the run up with `ordered_run_setup` (`pipelex/pipeline/ordered_run_setup.py`), an async context manager yielding the `PipeJob`:

```python
async with ordered_run_setup(order=order, method=method) as pipe_job:
    ...  # serialize the job for the workflow, or run it
```

It does what the runner's `/start` did in the request until it only dispatched. A written tree's `requirements.txt` is judged first, naming no path on the worker (`ensure_served_method_requirements_met`). A method whose `validated_runtime_version` is not the running runtime's version (`running_runtime_version()`), an unstamped one included, is validated first, load and dry run, as `/validate` judges it (`validate_bundles_in_process`), under the run's own maximum declared item count and `/validate`'s mock budgets and deadline; a stamped one is loaded once, for the run. With no `pipe_code`, a tree's entry pipe is selected by the MTHDS protocol's rule, its refusals naming the method as the request or the package's address (`ordered_method_label`), never by its folder on the worker. Then `pipeline_run_setup` loads the method as the caller's own, resolves the pipe, shapes the raw inputs, opens the tracer and builds the job. A method that does not load raises the `ValidateBundleError` the start answered while it loaded the method itself, so the run fails with `method.invalid` and its located items, and a run with no single entry pipe or with inputs that do not fit fails with the start's former code too. The setup is released when the body exits, however it exits.

A plugin contributes one per token it serves by calling the registrar menu in its `register`, passing the token as a raw string (no enum, no cast):

```python
registrar.add_orchestrator(mode="temporal", orchestrator=TemporalOrchestrator())
```

Constructing the orchestrator instance must be **import-light** — it must not import the host-runtime SDK (`temporalio`, …) at module scope or in its `__init__`. The heavy import happens lazily inside `execute` (and a friendly `MissingOrchestratorError` is raised there if the mode's extra is absent), so discovering and registering the plugin never pulls the SDK. This is what keeps boot import-light even on a process that will never use the mode.

### Security refusals are logged where they are raised

A refusal a security rule makes during a run logs one [security event](./error-model.md#security-refusals-and-the-security-event), in the process that raised it. The runner that dispatched the job logs a run failure only when nobody reported it: a refusal `PipeRun` raised and logged in this process is found reported, and so must be a failure rebuilt from a worker's report, whose worker logged it, while a refusal raised in this process that the orchestrator did not log, such as an input URL the SSRF guard refuses while it uploads the inputs before it dispatches, is logged by the runner, naming the run. A `/start` run, whose failure the dispatching side never sees, is covered by the same rule. An orchestrator that runs the job in this process to its end, as core's DIRECT does through `PipeRun`, owes nothing more. One that runs it in another process owes two things there: it calls `emit_security_event_for_run` (or `emit_security_event` with the run's identity) on every failure at the boundary where it leaves the process that raised it, before converting it for the wire, and it calls `mark_security_event_emitted` on every error it rebuilds from another process's report, a batch branch's included, on the outermost error of the chain it raises, so that neither its own boundaries nor the runner log a refusal a second time: an error the orchestrator raises unmarked is one the runner logs, and an error carrying a code of its own chained above a marked one is a new refusal. Both functions live in `pipelex.errors.security_event`.

### A leaf's fetches are held to the formats its metadata carries

A leaf that fetches a file from an `http(s)` address in a process of its own does not see what the pipes running it hold that file to, so each assignment carries it in `job_metadata.fetched_file_constraints`. A host puts it in force around every leaf with `checking_fetched_files(constraints=job_metadata.fetched_file_constraints)`, in the one scope its leaves share, and does nothing where it dispatches them: each assignment already carries everything in force for its step, and a batch branch's job what concerns that branch. See [a fetched file is held to the slots that receive it](distributed-content-generation.md#a-fetched-file-is-held-to-the-slots-that-receive-it).

A host that sets memory aside for the files of a leaf can also hold each of their downloads to what it set aside, with `bounding_fetched_bytes`: see [a host can bound one download](distributed-content-generation.md#a-host-can-bound-one-download). When it has read one of them already, it can give the leaf that file with `handing_files`: see [a host can hand over a file it has fetched](distributed-content-generation.md#a-host-can-hand-over-a-file-it-has-fetched).

### A run's delivery is two steps

A finished run's `DeliveryAssignment` is delivered by `DeliveryExecutor` (`pipelex/pipe_run/delivery_executor.py`) in two steps, and the boundary between them is part of the contract an orchestrator follows:

1. **The host step**, `execute_host_delivery`, stores a completed run's result files and notifies the host's own webhooks, such as a deployment's completion target. It raises when either fails, and a durable orchestrator may retry it. It takes the run's `read_scope`, required with no default as `storage_scope` is: when the run's main output holds a stored `Text`, `Markdown`, `Html` or `JSON` value, `main_stuff.json` carries its reference and the Markdown, HTML and viewer files load it under that scope, so an orchestrator that runs the step apart from the run passes the read scope of the run's `RunMetadata` along with its storage scope.
2. **The caller step**, `execute_caller_delivery`, sends each of the caller's webhooks the signed `run.finished` event ([Webhooks](../api-server/webhooks.md)). A delivery that fails never raises: it is logged and changes nothing of the run. The step raises `ValueError` only for a `host_attempt` below 1 while the run has caller webhooks, a fault of the orchestrator's, which passes its retry number counted from 1, never a counter that starts at 0.

The caller step runs **last and once**, after the host step has settled, with the status the run ends with: when the host step fails on a completed run, the run fails with the host step's error, and the caller is told it failed, with that error's problem, never that it completed. `run_ending_after_host_failure` gives that status and problem, and a run that had failed keeps its own. `DeliveryExecutor.execute` runs both steps in order, in one process, as core's DIRECT does through `PipeRun`. An orchestrator that runs the delivery as a durable step of its own runs the two as **separate steps**, the caller step once the host step has succeeded or exhausted its retries, so that a retried host step never sends the caller's event again. A retried caller step re-sends each event under the same `webhook-id`. Within one attempt at the step, the event's `attempt` increases from 1. To continue the count across its retries, the orchestrator passes `execute_caller_delivery` its own attempt at the step as `host_attempt`: the step then numbers its calls after every call its earlier attempts could have made, `ATTEMPTS_PER_STEP` per URL each, so `attempt` keeps increasing under one `webhook-id`, though it skips the numbers of calls a lost attempt never made. An orchestrator that passes no `host_attempt`, as `DeliveryExecutor.execute` runs the step once with the default of 1, numbers every attempt at the step from 1 again. Either way, a receiver deduplicates on `webhook-id` and reads `attempt` as informational.

### A missing orchestrator is a generic, plugin-decoupled error

A token with no registered orchestrator (its plugin is not installed) raises `MissingOrchestratorError(mode=...)` (`pipelex/runtime_bridge/exceptions.py`). The message names the token but **no orchestrator** — *"No orchestrator is registered for orchestration mode '{mode}'; is its plugin installed?"* — so core stays fully decoupled from its plugins (it never spells out the Temporal or Mistral Workflows backend). The one special case is the core `"direct"` token: its orchestrator is always present, so a miss there reports a boot/discovery fault, `runtime.unexpected`. The message rides only the operator view; a caller reads the sentences of the error's code: `pipelex.plugin.not_found` for a mode the deployment configured, and `runtime.unsupported` for a mode the request named that this runtime does not offer.

---

## Bundle validators: the `/validate` counterpart

`/validate` rides the same open-token seam as `execute`. A **bundle validator** produces a validation verdict for one orchestration mode, the way an orchestrator runs a pipe for one mode: the core `direct` plugin contributes the in-process validator, and an external orchestrator plugin contributes a worker-dispatched validator under its own token — which core never names. A host runtime resolves the requested mode and dispatches through the `BundleValidatorRegistry` on the hub instead of branching on a backend.

A validator satisfies `BundleValidatorProtocol` (`pipelex/plugins/bundle_validator_registry.py`):

```python
class BundleValidatorProtocol(Protocol):
    async def validate_bundles(
        self,
        *,
        mthds_contents: list[str] | None,
        mthds_sources: list[str] | None,
        allow_signatures: bool,
        library_dirs: "Sequence[Path] | None",
        caller_identity: CallerIdentity | None,
        graph_pipe_code: str | None,
        submitted_files: "Mapping[str, bytes] | None",
        method_dir: "Path | None",
        methods_dirs: "Sequence[Path] | None",
        read_scope: str | None,
        request_id: str | None,
    ) -> BundleValidationVerdict: ...
```

The quoted annotations are forward references because `Mapping`, `Sequence` and `Path` are imported under `TYPE_CHECKING` in `bundle_validator_registry.py`; a plugin that imports them at module scope can use the unquoted form.

Two contract points distinguish it from `OrchestratorProtocol.execute`:

- **No fire-and-forget arm.** Validation is inherently blocking, so — unlike orchestration's `execute`/`start` split — there is no `start` counterpart and no `supports_fire_and_forget` capability flag.
- **Verdict-as-value, not raise.** `validate_bundles` *returns* the verdict — `BundleValidationVerdict` is the union of the valid arm (a `ValidationReport`) and the invalid arm (a `BundleValidationFailure`, `pipelex/errors/bundle_validation_failure.py`, carrying the refusal's problem in the operator view and its `validation_errors`) — and raises only for a no-verdict infra fault, which a host runtime maps to a 5xx. This is the same valid/invalid pair the API maps onto its 200-always `/validate` wire, so the verdict contract is backend-independent. The failure crosses process boundaries as a model, and the host that serves the verdict projects its problem to the view of whoever asked.

The seam is deliberately typed at the MTHDS-protocol level (`ValidationReport` from `mthds.protocol`), not the concrete `PipelexValidationReport` envelope: the concrete report's module reaches the hub, so naming it from this hub-reachable seam would close an import cycle, and the seam is generic across orchestrators (language-standard altitude), so it speaks the protocol report — the Pipelex-runtime envelope is the concrete `ValidationReport` subtype the validators actually produce, and the API recovers that precise type at its edge. `library_dirs` is host context the in-process arm needs to load the method library; a worker-dispatched arm ignores it — its worker loads its own library.

`caller_identity` is who asked for the validation: the `user_id` and `extras` the host would state on a run, as a `CallerIdentity` (`pipelex/system/caller_identity.py`). It is required, with `None` meaning "nobody", so a host cannot leave it out by accident: a validation is not a run and has no `RunMetadata` to carry its caller, and without this argument its telemetry — the sweep's `pipe_dry_run` event and its dry runs — reported under the deployment's configured id. The in-process arm hands it to `validate_bundles_in_process`, which makes it the ambient caller for the whole pass; a worker-dispatched arm must carry it to the worker and do the same there. A `PipelexMTHDSProtocol` exposes the caller it was built for as `caller_identity`, so a host runner passes `caller_identity=self.caller_identity`.

`graph_pipe_code` names the pipe the verdict's best-effort `graph_spec` is drawn from. It is resolved the way a run resolves its entry pipe, so a bare pipe code or a qualified `domain.pipe_code` both work, and `None` keeps the default target. For a method tree handed as `method_dir`, that is its entry pipe by the MTHDS protocol's rule, and a tree with no entry pipe gets no graph; for `mthds_contents`, it is the first `main_pipe` declared. A host passes a target when the graph must show another pipe, or when it has already settled the pipe a selector-less run of the same request would execute. It is required for the same reason as `caller_identity`: a validator that dropped it would silently graph another pipe. A target that does not resolve degrades the graph to `None` like any other graph-arm failure and never changes the verdict. The in-process arm hands it to `validate_bundles_in_process`; a worker-dispatched arm must carry it to the worker's graph arm.

`submitted_files`, `method_dir` and `methods_dirs` say what the method is made of besides its contents. `submitted_files` are the files submitted with `mthds_contents` that their steps read, such as a `PipeDocGen` step's template file, keyed by the path the step names. `method_dir` names a method sent as a tree, or fetched by address, in place of `mthds_contents`, which is then `None`: the directory the host wrote the tree into and holds as written, with the dependency trees it ships in `methods_dirs`. Each is required, `None` meaning there is none, so a validator cannot drop the files a valid method needs and refuse it for a missing file.

`read_scope` is the scope the host named for the validation: on a multi-tenant host, the organization it serves, the same trusted prefix a run of the request reads under. A worker-dispatched arm hands the method's trees to its worker through that scope's blob store, as an orchestrator copies a job's trees into the store its workers read before it dispatches ([the method file store slot](#the-method-file-store-slot)): it holds every tree it validates there, names each by its digest, and the worker reads them through its method file store under the scope, building every key from it and never from what the request names. `None` means the host named no scope, as a single-tenant deployment does, or a multi-tenant host serving a caller who belongs to no organization, and then no blob store is scoped to the caller: a worker-dispatched arm has none to hand the method through and must not make one up, such as one under the caller's id, where nothing lists or erases what a validation would leave. Whichever arm validates, the jobs of its dry runs carry the scope: the in-process arm passes it to `validate_bundles_in_process(read_scope=…)`, and the worker of a dispatched arm passes the one it received. The in-process arm reads the method's own files from the trees its process holds, and a step that reads an address named by a value of the method gets a stand-in ([stand-ins](dry-run-mock-generation.md#stand-ins-for-the-texts-a-methods-values-point-at)). It is required for the same reason as `caller_identity`; a host runner passes the read scope it was built with, which `pipelex-api` builds from the request's own `read_scope` and never from the caller's id.

`request_id` is the inbound request id the host is serving, so the log lines the validation writes carry the id the caller was answered under, wherever they are written. It follows the rule a run's request id follows: one to 128 ASCII letters, digits, `_` or `-` (`validate_request_id` in `pipelex/system/job_metadata.py`), and any other value is the host's bug, refused with a `RunParameterError` before any work, never turned into a verdict. The in-process arm hands it to `validate_bundles_in_process`, which binds it on the log context for the whole sweep, its graph arm included; a worker-dispatched arm must put it on the payload it dispatches and bind it in the worker around the sweep there, since the host's own binding does not cross a process boundary. It is required for the same reason as `caller_identity`, `None` meaning the host serves no request: a validator that dropped it would leave its worker's lines with no request id. `pipelex-api` passes the id its request-id middleware took from the inbound `X-Request-ID` header or minted, the one echoed on the response.

A plugin contributes one per token, right next to its orchestrator:

```python
registrar.add_orchestrator(mode=DIRECT_ORCHESTRATION_MODE, orchestrator=DirectOrchestrator())
registrar.add_bundle_validator(mode=DIRECT_ORCHESTRATION_MODE, validator=DirectBundleValidator())
```

The failure modes mirror the orchestrator seam exactly: a duplicate token fails loud at discovery (`DuplicateBundleValidatorError`, naming both plugins), and a lookup miss raises `MissingBundleValidatorError` — the same generic, plugin-decoupled message shape as `MissingOrchestratorError` (*"is its plugin installed?"*), with the same `"direct"` special case reporting a boot/discovery fault.

---

## HTTP error mappers: rendering an orchestrator's transport faults

An orchestrator's *runtime* (a Temporal client, a Mistral workflow runner) raises SDK-specific transport faults — a server unreachable, a workflow timeout — that a host runtime serving HTTP must turn into a proper error response, not a catch-all 500. But core names no web framework and the SDK lives only in the plugin, so the host (`pipelex-api`) cannot itself know how to classify `temporalio.TemporalError`.

The plugin bridges that gap by contributing a **framework-agnostic mapper** — a function from one exception type to the `PipelexError` it stands for (`pipelex/base_exceptions.py`), whose code classifies it:

```python
registrar.add_http_error_mapper(
    exc_type_provider=lambda: TemporalError,  # SDK imported only when a host resolves the mappers, never at register
    to_pipelex_error=lambda exc: OrchestratorUnavailableError(...).with_error_code(
        CoreCode.RUNTIME_UNAVAILABLE
    ),  # an error of the plugin's own, classified by its code
)
```

The exc type is supplied as a **provider thunk**, not the bare class, on purpose: naming `temporalio.TemporalError` requires importing `temporalio` (the whole SDK), so a bare `exc_type=` would force that import at `register` — breaking the import-light invariant for a plugin that hard-depends on a heavy SDK. The provider defers the import to read time (a host runtime's app construction), where the plugin — and therefore its SDK — is by definition installed.

The contract is deliberately split so no layer overreaches:

- **The plugin** owns *classification* — which exception, and which code it carries, which decides its status, its domain and whether a retry can help. It stays import-light: `register` only records the provider + closure; the SDK import happens when the provider runs at read time (and the `to_pipelex_error` closure when the mapper is first invoked), never at registration.
- **Core** owns *transport* — `registrar.get_http_error_mappers()` runs every provider, builds the `{exc_type: mapper}` dict, and is fail-loud on a duplicate *resolved* exception type (naming both plugins). `PipelexError` is a core type, so the seam carries **no** web-framework import.
- **The host runtime** owns *presentation* — at app construction it iterates the resolved mappers and wraps each into one framework error handler (FastAPI, …) that runs the mapper, then renders the error's problem through its own RFC 9457 path, in the view the request's identity gives it (see [Error Responses](../api-server/error-responses.md#views-chosen-by-identity)). FastAPI / Starlette stays only in the host; core and the plugin import neither.

This is what lets the public `pipelex-api` base be orchestrator-agnostic and still render a Temporal (or Mistral) transport fault correctly: install the flavor's plugin and its mapper rides in; install none and there is simply nothing to wrap. The capability is optional, contributing one method to the plugin contract.

---

## Boot-orchestrator plugins: claiming the runtime

Some orchestrators don't just serve a per-call mode — they reconfigure the whole process to run *as* that runtime (a Temporal worker). Such a plugin **claims process-global hub slots**, but only when the core-owned boot gate names it. `boot_orchestrator == self.name` means "boot this process as a Temporal-default runtime", not "the Temporal plugin is on". The gate is a backend-agnostic name-match — core names no orchestrator, and `register` reads no config file (the rich orchestrator config self-loads inside the thunks):

Not every orchestrator goes this far. A per-call-only plugin — our Mistral Workflows plugin is the minimal example — contributes just its `"mistral-workflows"` orchestrator and claims **no** hub slots: its router is installed per workflow invocation by the workflow body itself, so there is no process-global boot slot to claim and it never participates in the boot gate below. The boot-orchestrator machinery in this section applies only to a plugin that boots the process as its runtime (today, our Temporal plugin).

```python
if registrar.boot_orchestrator == self.name:
    registrar.claim_content_generator(_make_temporal_content_generator)  # a thunk, not an instance
    registrar.claim_task_manager(_setup_temporal_task_manager)
    registrar.claim_pipe_router(_make_temporal_pipe_router)
    registrar.claim_pipe_run(_make_temporal_pipe_run)
    registrar.claim_isolated_execution_probe(_temporal_isolated_execution_probe)
    registrar.add_teardown(_teardown_temporal)
```

Each `claim_*` takes a **thunk** (a zero-arg factory), never a constructed instance. The thunk runs only at the boot apply-point, so `register` itself imports no `temporalio` — even on a worker. This is the deferred-thunk rule that keeps the import-light invariant intact at boot.

### The isolated-execution-probe slot

The first four slots swap in the runtime's implementations of core execution services. The fifth, `claim_isolated_execution_probe`, is different in kind: its thunk resolves not a service but an **ambient predicate** (`Callable[[], bool]`) reporting whether the current call runs inside an isolated sub-execution — a Temporal activity — whose side-effecting emissions must not be written into the parent run's replay-deterministic buffer. `ReportingManager` consults it (`hub.is_in_isolated_execution()`) to route an activity-side usage emission to the per-process log instead of the workflow's registered buffer. A scoped event log (`runtime_hub.scoped_event_log`) set by the activity's own code comes first: the emission goes into it and nowhere else, which is how an activity captures its leaf's usage to return it with its result (see [the scoped override](execution-graph-tracing.md#event-log-transport-and-the-scoped-override)). The override is a ContextVar, so a workflow's scope never reaches an activity, co-located or not. It exists as a hub slot for the same reason the others do: only a boot-orchestrator plugin whose runtime has a replay/activity split knows how to answer, and core names no such runtime. Unclaimed (any in-process boot), the hub's core default answers "never isolated" — the in-process orchestrator has no such split.

### The workflow-execution-probe slot

An orchestrator that runs controller pipes inline in workflow code, and re-executes that code from the start when it replays a workflow (a Temporal worker after an eviction or a restart), would otherwise re-open each controller's pipe span on every replay with a fresh random id and a new start, and export it again at its end. `claim_workflow_execution_probe` lends pipelex's telemetry what only the orchestrator knows. Its thunk resolves a probe, `WorkflowExecutionProbe` in `pipelex/system/telemetry/workflow_execution.py`, which answers for the current call the `WorkflowExecutionProtocol` of the workflow code it runs in, or `None` outside workflow code, in an activity for instance:

- `is_replaying()`: whether the code re-executes history a previous execution already ran (Temporal's `workflow.unsafe.is_replaying_history_events()`);
- `time_ns()`: the workflow's own clock (`workflow.time_ns()`);
- `random()`: a random generator the workflow seeds, dedicated to span ids so that drawing from it never shifts the workflow's own draws (`workflow.new_random("<a name>")`, kept on the workflow instance);
- `is_unwinding(error=…)`: whether an exception leaves the workflow running, so the pipe runs again in a later execution. Only these qualify: the orchestrator tearing the workflow code down on an eviction, with its own exception, `GeneratorExit` or a cancellation it raises while it evicts, and an error that fails the workflow task rather than the workflow, which the orchestrator retries by replaying. Anything else is the pipe's real end and exports its span with the failure: an error that fails the workflow, at whatever depth it is raised, and a cancellation of the workflow or the run. For Temporal, that is true while the workflow is evicted, and otherwise for an error that `workflow.is_failure_exception` does not recognise and that is not an `asyncio.CancelledError`, which the SDK turns into the workflow's cancellation or failure at its top level. `is_failure_exception` tests the worker's `workflow_failure_exception_types` by `isinstance` wherever the error is raised, so a worker listing `PipelexError` there exports a nested pipe's failure. Answer from the orchestrator's state, never from the error's type alone.

With the slot claimed, a pipe span opened in workflow code takes its id from that random, through the tracer provider's id generator (`ReplaySafeIdGenerator`), which draws from it for pipe spans alone, and its start and end from the workflow's clock, the time of the task being processed, so a replay recomputes the span the live execution opened, and the children it already exported keep their parent. Only the live execution ends the span, which is what exports it: an end reached while replaying, or on an unwinding exception, leaves the span unexported, and the execution that runs the pipe to its real end exports it once (`pipelex/system/telemetry/replay_safe_spans.py`). Pipelex asks `is_unwinding` before `is_replaying`, reads where a span was opened from its start, so a span that started on the workflow's clock and ends on `GeneratorExit` is a teardown's close, never its real end, even when the probe, asked from another thread, could not tell it runs in workflow code, and a span opened anywhere else always ends for real without asking the probe, and never lets a probe that raises as a pipe ends change how the pipe ends, its error or its result: that end is then not counted, with a warning. The rules apply to a tracer whose provider draws ids through `ReplaySafeIdGenerator`, as Pipelex's own telemetry manager's does (`TelemetryManagerAbstract.is_otel_tracer_replay_safe`); an injected manager's tracer from another provider keeps random ids, the wall clock and every end. A pipe whose workflow crossed an eviction therefore yields one span, with the start it had before the eviction, under the parent it always had, the host's span included when the run joined the host's trace. The model is `temporalio.contrib.opentelemetry`'s replay-safe tracer provider, except that its spans start on the wall clock when live and on the workflow's clock when replayed, where these always read the workflow's clock, so the start is the same whichever execution exports the span.

The probe lives in a slot below both hubs, `workflow_execution_slot`, because its readers, `PipeAbstract` and the id generator, cannot import `runtime_hub` (see [the hub layering](../contribute/hub-layering.md)). The boot installs the claimed probe and both teardown paths reset the slot. Unclaimed, the core default answers `None` everywhere: the in-process orchestrator never replays, and every span keeps a random id and the wall clock. The slot is kernel-tier, a probe constructing no `Pipe`.

### The method file store slot

A run names the files of its method by the digest of their method tree, and a leaf reads one, such as a `PipeDocGen` step's template file at its print or the files of an out-of-process `PipeFunc` call, through the method file store (`MethodFileStoreProtocol` in `pipelex/core/method_trees/method_file_store.py`): `read_tree_listing(tree_digest=…, read_scope=…)` returns the tree's listing, and `read_blob(sha256=…, read_scope=…)` a file's bytes, each `None` when the store does not hold it for that read scope. The caller checks the listing against the digest and each blob against the listing (`pipelex/core/method_trees/method_files.py`), so a store only serves bytes. A plugin whose activities run apart from the process that loaded the method claims the slot with `claim_method_file_store`, a thunk like the others, and its store serves the trees that process listed, from wherever the host put them. The slot is kernel-tier, a store constructing no `Pipe`. Unclaimed, the hub's core default is the local store, `LOCAL_METHOD_FILES`, which serves the trees this process's libraries hold while they hold them.

The host puts them there at one moment: an orchestrator that runs a job out of process copies every tree the job's crate names into the store its workers read **before its `execute` returns**, and every tree of an order's method before its `start` returns. The runner may drop the library holding a tree and the files it was listed from as soon as the orchestrator returns: `/start` deletes the temporary directory it wrote a request's files into when `start` returns. `read_stored_trees(tree_digests=pipe_job.library_crate.tree_digests(), read_scope=…)` in `pipelex/core/method_trees/method_files.py` reads them for that copy, each one as a store keeps it, its listing under the tree's digest and each distinct file under its SHA-256, checked against the digest. The contract is on `OrchestratorProtocol` too. An orchestrator running the job in the runner's process copies nothing. A `start` has no crate yet: the trees it hands over are the order's method, its written tree held in `WRITTEN_METHOD_TREES` and its methods directories, and the worker's setup builds the crate as it loads them.

Because the gate is a name-match, `boot_orchestrator` must name a plugin that actually registered. After discovery, `Pipelex.setup` rejects a `boot_orchestrator` that no registered plugin carries — a typo or a missing plugin (e.g. `--orchestrator temporal` without the Temporal plugin installed) raises `UnknownBootOrchestratorError` instead of silently running in-process: nothing would claim the hub slots, so the process would otherwise fall through to the core defaults and execute on the wrong runtime. The check matches against **plugin names** (the same namespace the gate uses), not the `orchestration_mode` registry — a plugin's name and the token(s) it serves are separate namespaces that *may* differ, even where a shipped plugin keeps them identical (our Temporal plugin is named `temporal` and serves `temporal`). The error names no specific plugin, keeping core decoupled.

### Injection precedence

At each ordered hub slot, `Pipelex.setup` resolves in this precedence:

1. an explicit `setup()` parameter (test/host injection) — always wins;
2. a plugin slot-claim thunk;
3. the core default.

A slot claim must never silently override an explicit injection. Only the content generator and pipe router take an explicit `setup()` parameter; the other slots skip step 1 — the task manager (no core default either — unclaimed means no task manager wiring at all), the isolated-execution probe (whose core default is the always-False predicate above), the workflow-execution probe (whose core default answers `None`), and the pipe run (plugin thunk or core default, nothing else). Teardown runs the plugin-registered teardown callbacks **LIFO**, before core teardown, so a worker's in-flight runtime resources release first.

---

## Operational commands ship as console scripts

The plugin seam does **not** contribute commands to the host `pipelex` CLI. An operational command — a worker daemon, a one-time namespace bootstrap — is a daemon/utility, not a way a pipe *runs*, so a plugin that needs one ships its own `[project.scripts]` console script, which pip materializes into a standalone executable. Nothing is harvested onto `pipelex` at import time, so a broken or colliding plugin can never brick `pipelex --help` / `doctor` / `init`.

Our Temporal plugin follows this rule: its `worker` and `setup-namespace` commands ship as that plugin's own console script, declared in the plugin distribution's `pyproject.toml`:

```toml
[project.scripts]
my-runtime = "my_package.my_cli:app"
```

Because the script is declared by the plugin distribution itself, it travels with that dist — nothing in core to harvest or move.

---

## The Orchestrator SPI

What an out-of-tree orchestrator imports *is* a contract. The SPI is a documented, versioned set of modules and symbols (gated by `PLUGIN_API_VERSION` in `pipelex/plugins/contract.py`) — not an `__init__.py` re-export shim. It is sized to what a real orchestrator (our Mistral Workflows plugin) actually imports, not guessed. Anything an orchestrator needs that is *outside* this surface is a design bug — promote it into the SPI or remove the need.

| Area | Modules / symbols |
|---|---|
| Boundary serialization + boot | `pipelex.runtime_bridge.serialization` (`serialize_pipe_output`, `serialize_completed_output`, `PIPE_DISPATCH_ERRORS`), `pipelex.runtime_bridge.payloads` (`PipelexPipeRunInput`, `PipelexPipeRunOutput`, `PipelexPipeDispatchAck`), `pipelex.runtime_bridge.bootstrap` (`ensure_pipelex_booted`) |
| Mode + delivery + errors | `pipelex.runtime_bridge.orchestration_mode` (`OrchestrationMode`, `DIRECT_ORCHESTRATION_MODE`), `pipelex.runtime_bridge.delivery_mode` (`DeliveryMode`), `pipelex.runtime_bridge.exceptions` (`MissingOrchestratorError`, `PipelexBridgeDispatchError`), `pipelex.errors.security_event` (`emit_security_event_for_run`, `emit_security_event`, `mark_security_event_emitted`) |
| Working-memory hydration | `pipelex.runtime_bridge.primitives.hydration` (re-hydrate `working_memory_raw` → typed `WorkingMemory`; stayed open because it is host-agnostic — used by core delivery and the open `pipelex-api` runner, and re-used across the boundary by the commercial plugins) |
| Plugin contract | `pipelex.plugins.contract` (`PipelexPlugin`, `PLUGIN_API_VERSION`), `pipelex.plugins.registrar` (`PluginRegistrar` menu: `add_orchestrator`, `add_bundle_validator`, `add_http_error_mapper`, `claim_*`, `add_teardown`; read accessor: `get_http_error_mappers`), `pipelex.plugins.orchestrator_registry` (`OrchestratorProtocol`), `pipelex.plugins.bundle_validator_registry` (`BundleValidatorProtocol`, `BundleValidationVerdict`) |
| Execution protocols | `PipeRouterProtocol` (incl. the [`run_batch_branch`](./pipe-routing-and-execution.md#the-batch-branch-hook) fan-out hook — concrete default, override it only to isolate batch branches — and the [`advise_on_batch`](./pipe-routing-and-execution.md#the-batch-advisory-hook) hook, which a durable router overrides so that its runs are not told to use durable execution), `PipeRunProtocol`, `ContentGeneratorProtocol`, the task-manager protocol |
| Payload / core types | `PipeJob`, `PipeOutput`, `DeliveryAssignment`, `WorkingMemory` (+ factory, `dump_for_transport`), `JobMetadata`, `LibraryCrate` |
| Library + hub scoping | `set_current_library` / `get_current_library`, `scoped_pipe_router`, `get_class_registry` (per-call library hydration via `library_crate_dump`) |
| Tracing / graph hooks | `trace_events`, `graph_tracer_manager`, `tracing_assembly` (per-step trace/usage events across the boundary) |

!!! warning "Not in the open SPI"
    The host-side bridge entry point, the cross-process dispatch primitives (boundary delivery, pipe classification, submitter-side hydration, trace flush, scoped-library, and the submit-arg envelope), and the transport-prep helpers were all extracted **out of open core**. Pipelex's own host-runtime embedding is a commercial capability — our Temporal and Mistral Workflows plugins build on that closed side; a third-party out-of-tree orchestrator compiles against the **open** rows above only.

---

## Worked example: our Temporal plugin

Our Temporal plugin — external, closed-source, shipped as its own distribution — is the reference orchestrator plugin. Its `register`:

- **always** (regardless of the boot gate): contributes a single `TemporalOrchestrator` registered once under the `"temporal"` token (import-light; `temporalio` is pulled lazily inside `execute`/`start`), the matching `TemporalBundleValidator` under the same token (the worker-dispatched `/validate` arm), and an HTTP error mapper classifying Temporal transport faults. The orchestrator advertises `supports_fire_and_forget = True`; its `execute` awaits completion and reports `make_workflow_id(...)`, its `start` hands the order's method to the workers, enqueues the workflow with the order, and returns a `PipelexPipeDispatchAck` carrying the workflow id, the workflow's first activity setting the run up through `ordered_run_setup`;
- **only when `boot_orchestrator == "temporal"`**: claims the content-generator / task-manager / pipe-router / pipe-run / isolated-execution-probe hub slots with thunks and registers the teardown callback — booting this process as a Temporal-default runtime.

The orchestrator itself keeps the `WorkflowExecutionError` catch and the `make_workflow_id` recompute in the blocking `execute` arm. It serializes its `PipeOutput` through `pipelex.runtime_bridge.serialization`, shared with the core DIRECT orchestrator so the boundary shape cannot drift.

The Temporal plugin is **external** — it ships as its own distribution and is discovered through a `pipelex.plugins.interpreter` entry point in that dist's `pyproject.toml`, not through `BUILTIN_PLUGINS`. Core's built-ins hold only the always-shipped inference and `direct` plugins and explicitly exclude Temporal — split by layer across `pipelex/providers/builtins.py` (the kernel adapters) and `pipelex/interpreter_plugins/builtins.py` (the interpreter-touching `direct` and `pipe_func` plugins, which is also where the two halves are composed); installing the plugin is all it takes to make the `"temporal"` orchestrator available — zero config, no core import of `temporalio`. Its operational `worker` / `setup-namespace` commands ship as that dist's own standalone console script, so they travel with it.

---

## Authoring an out-of-tree orchestrator plugin

A third-party host-runtime plugin is a distribution that:

1. defines a plugin class (`name`, `targets_api`, `register`) whose `register` calls `add_orchestrator(mode=..., orchestrator=...)` for the mode(s) it serves — import-light;
2. compiles its orchestrator against the Orchestrator SPI above (and nothing outside it);
3. advertises itself under the `pipelex.plugins.interpreter` entry-point group — an orchestrator constructs `Pipe`-aware objects, so it is interpreter-layer, and the group is how a plugin declares that. Publishing an orchestrator under `pipelex.plugins.kernel` instead raises `PluginLayerViolationError` at register time. See [Inference Backend Plugins](inference-backend-plugins.md#shipping-it-as-an-out-of-tree-plugin) for what each group means; the pre-split `pipelex.plugins` group is retired and now fails startup:

```toml
[project.entry-points."pipelex.plugins.interpreter"]
my_runtime = "my_package.my_plugin:MyRuntimePlugin"
```

An interpreter-group plugin is *not* restricted to interpreter-layer capabilities — the cross-check runs one way only. Our own Temporal plugin contributes an orchestrator and an HTTP-error mapper (kernel-tier) from the same `register`, which is why the rule is asymmetric.

Installing the distribution makes the mode available; uninstalling removes it. No core change, no central registration list. A discovered plugin can be quarantined without uninstalling via the `runtime.plugins.disabled` denylist (see [Inference Backend Plugins](inference-backend-plugins.md) for the shared discovery/denylist machinery).
