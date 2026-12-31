---
title: "Runtime Bridge & Transport"
description: "The backend-neutral seam that carries a pipe run across process boundaries — boundary DTOs, LibraryCrate propagation, deferred hydration, and per-call registry/library isolation — and where open core ends."
---

# Runtime Bridge & Transport

This page is for contributors working on Pipelex internals. For the capability overview, see the user-facing [Distributed Execution](../distributed-execution/index.md) page instead.

Pipelex runs a pipe either **direct** (everything in one Python process) or **distributed** on a host runtime (a separate worker process, potentially on another machine). Both paths reach pipe execution through the same framework-agnostic **runtime bridge**. This page documents that bridge backend-neutrally: the boundary data types, how a library snapshot and working memory cross a process boundary, and how concurrent runs stay isolated. The concrete realizations — Temporal-backed durable execution and the Mistral Workflows integration — are commercial Pipelex platform capabilities; their backend-specific topology lives in their own plugin repos.

!!! info "A commercial capability rides on this seam"
    Pipelex's own host-runtime embedding — running a pipe as durable, distributed workflows — is part of Pipelex's [workflow-orchestration offer](https://pipelex.com/products#durable-execution). This page documents the **open seam** and the **open boundary types**; the cross-process plumbing that drives them is not part of open core (see [Where open core ends](#where-open-core-ends) below). For the orchestrator extension point a third-party backend compiles against, see [Orchestrator Plugins](./orchestrator-plugins.md).

---

## Direct vs distributed, one bridge

| Mode | Where pipes run | How the PipeJob travels |
|------|-----------------|--------------------------|
| **Direct** | All pipes in the same process. Library, class registry, and pipe resolution are shared in-memory. | Stays in-process; no serialization. |
| **Distributed** | The PipeJob is serialized and sent to a worker — a separate process. | Crosses the boundary as structured JSON, carrying a serializable library snapshot. |

Both modes share the same pipe definitions, library loading, and controller logic. The only difference is *where* a pipe runs and how its `PipeJob` gets there. Distributing execution across separate processes introduces problems that don't exist in-process — those problems, and their solutions, are this page's subject. For the routing layer that sits above the bridge (how a controller dispatches its child pipes in each mode), see [Pipe Routing & Execution](./pipe-routing-and-execution.md).

---

## The boundary data types

Three open-core Pydantic models are everything that crosses a process boundary.

### PipeJob — the unit of execution

`PipeJob` (`pipelex/pipe_run/pipe_job.py`) carries everything needed to run a single pipe:

| Field | Purpose |
|-------|---------|
| `pipe` | The resolved pipe object (concrete operator or controller). |
| `working_memory` | Runtime data store — typed `Stuff` objects keyed by variable name. |
| `working_memory_raw` | Raw JSON dict of working memory for deferred hydration (cross-process only). |
| `pipe_run_params` | Execution config: run mode (LIVE/DRY), output multiplicity, pipe stack for cycle detection. |
| `job_metadata` | Pipeline run ID, user ID, tracing context. |
| `library_crate` | Serializable library snapshot for distributed execution. |

### PipeOutput — the result that comes back

`PipeOutput` (`pipelex/core/pipes/pipe_output.py`) carries the run result. Like `PipeJob`, it has both a typed `working_memory` and a `working_memory_raw` dict — the raw field is how a result travels back across a boundary without requiring class resolution at every hop (see [Deferred hydration](#deferred-hydration)).

### LibraryCrate — a serializable library snapshot

A `LibraryCrate` (`pipelex/libraries/library_crate.py`) is a flat, serializable snapshot of the library — the pipes and concepts a worker needs to run the job:

```python
class LibraryCrate(BaseModel):
    concepts: dict[str, ConceptBlueprint | str]  # concept ref -> blueprint or description
    pipes: dict[str, PipeBlueprintUnion]  # pipe ref -> blueprint
    domains: dict[str, DomainBlueprint]  # domain code -> domain metadata
    source_map: dict[str, str]  # ref -> source file (error traceability)
    fingerprint: str  # SHA256 of serialized content
```

Domain is encoded in the dictionary keys (e.g., `scoring.WeightedScore`, `scoring.compute_score`), not in a structural container. `source_map` lets error messages trace back to origin files. The `fingerprint` enables idempotent loading — a worker that already loaded a crate with the same fingerprint skips the reload. The crate is a plain Pydantic model, so a host runtime serializes it as structured JSON in the job input — fully inspectable, not opaque bytes.

---

## The three cross-process challenges

Sending a pipe run to a separate worker process introduces three challenges that single-process execution never faces:

1. **Pipe resolution** — Controllers call `get_required_pipe()` to resolve child pipes. The worker's library must contain those pipes. → solved by **LibraryCrate propagation**.
2. **Dynamic class deserialization** — `.mthds` bundles generate Python classes at runtime (e.g., `RawText` inheriting from `TextContent`). A receiving process must have those classes registered before it can deserialize `WorkingMemory`. → solved by **deferred hydration**.
3. **Concurrent isolation** — One worker may run many jobs at once. Two jobs that each define a concept named `Result` with different structures must not share a class registry or library. → solved by **per-call scoping**.

---

## LibraryCrate propagation

The submitter builds a `LibraryCrate` from its loaded library (`pipelex/libraries/library_crate_factory.py`) and attaches it to the `PipeJob`. On the worker, the job's entry point loads the crate into a scoped library, registering the bundle's dynamic concept classes, so `get_required_pipe()` resolves every pipe at every level of nesting. Because a distributed run can fan out into nested jobs (a controller's child pipes), every nested job carries the same crate; loading is idempotent via the fingerprint, so re-receiving a crate already loaded on a worker is a no-op.

A load ends by validating the whole library (`Library.validate_library`), which checks every pipe against the concepts and pipes it depends on. That check is pure — it raises or returns, and leaves nothing behind that a run later reads — and the crate a worker receives was built from a library the submitter already loaded and validated. So a worker running the same pipelex version as its submitter can call `load_from_crate(library_id=…, crate=…, is_crate_prevalidated=True)`, which skips that final validation and the judgments of each pipe's authored templates, and nothing else: fingerprint idempotency, domain and concept loading with the registration of the dynamic classes, the resolution of their references to one another, the concept-cycle check, pipe construction with each pipe's other static checks, and source tracking all still run. The precondition belongs to the host: pass it only where submitter and worker ship on the same pipelex, as a deployment that builds them from one lockfile does. A crate from anywhere else keeps the default, validating load.

The judgments of an authored template are whether it parses (`check_jinja2_parsing`), whether each `@input` stands alone on its line (`validate_template_sigils`), the template lints (the private-name lint and the guard-lint on optional inputs, `pipelex/pipe_machinery/template_guard_lint.py`), and the checks that a pipe's templates read exactly the inputs it declares, made by its blueprint's validator when the blueprint is built or decoded (a `PipeCompose` template or construct, a `PipeLLM` prompt and system prompt, a `PipeImgGen`, `PipeSearch`, `PipeJudge` or `PipeDocGen` template) and again by a built `PipeLLM`, together with the parse and compile check of a `PipeCondition` expression. Each judges what the author wrote, each was made where the submitter validated the library, and none leaves anything behind that a run reads, so a prevalidated load builds its pipes inside `trusting_authored_templates()` (`pipelex/tools/jinja2/jinja2_parsing.py`), which skips them. Those judgments dominate the load of a method with large templates, each parsing the template again, and a worker loads the crate on the workflow thread, inside Temporal's 2 s deadlock window. What a run reads is still built from the templates: the images and documents a prompt presents, the paths a template reads. A host decoding a validated crate, as a worker decodes a run's start argument, opens the same scopes around the decode, so the blueprints' validators parse none of its templates there. The same scope skips the judgment of the examples and the default of a structure field, each searched for the field's `pattern`, which the validation made too: a library crate already validated is decoded and loaded without judging its examples again. A template a run renders is parsed again by the render, which refuses one that does not parse, and the template sandbox refuses at render time the private reads the lint would have refused at load.

Every crate load, prevalidated or not, also reads each template through `sharing_template_parses()`: the checks and analyses that read a template, which each parsed it on their own, share one parse of it for the whole load (`read_jinja2_template`). A prevalidated load therefore parses each authored template at most once, only for the state a run reads, and a validating load once for all its checks. A shared tree is only ever read; a render, which rewrites the tree it compiles, parses its own (`parse_jinja2_template`).

A process builds a crate's concept classes once. Building each structured concept's class with pydantic is most of a trusted load, and a worker loads the same crate again and again: every run of a stored method, every `PipeBatch` branch, which receives its parent's crate unchanged, and every replay of a workflow its cache evicted. So `load_from_crate` keeps the concepts and classes it built in a process-level cache keyed by the crate's fingerprint (`pipelex/libraries/crate_class_cache.py`), and a later load of the same crate registers the very same class objects into its own scoped registry instead of building them. A hit is only correct where the classes depend on the crate alone, so the cache serves, and is filled by, a load into a library holding no concept but the natives, as a freshly opened one does, and only when the load starts from the same class registry as the load that built the entry; `load_from_blueprints`, which loads a bundle's dependencies first, never uses it. Sharing the classes between runs is as safe as sharing them within one: a run's registry holds them and its teardown forgets them there alone, and only an entry whose classes are all complete is kept, so the rebuild every load still runs writes nothing to a shared class. Two crates declaring the same `domain.Code` with different fields have different fingerprints and get their own classes. Two declaring the same fields in another order share a fingerprint, which sorts every key it hashes, but not their classes: an entry records the order each structured concept declares its fields in, which a class and its concept's declared structure follow, and a load declaring another order misses and replaces it. `[interpreter.crate_class_cache] max_classes` bounds the classes kept over all crates, a class of many fields, inherited ones included, counting as several, the least recently used crate leaving first, and zero turns the cache off; two loads of one crate that miss together both build, and the first to finish is the one kept. A host test that measures the cost of a load, such as a concurrency test loading one crate many times, gives each load a distinct crate or sets the bound to zero.

`is_crate_prevalidated` skips nothing else: every pipe the load builds still runs its other static checks, and some of them depend on the environment, such as a `PipeDocGen` step resolving the document engine that prints it. A process that runs one step alone therefore loads that step and nothing else. The sandbox side of a `PipeFunc` call (`DirectPipeFuncExecutor._run_transported`, which a Daytona sandbox box runs) loads `LibraryCrate.restricted_to_pipe(pipe_ref=…)`, the crate's concepts and domains with the called step alone: the concepts type the transported memory and the output, the step binds its function, and the function receives the working memory and nothing else. A sibling step's checks are never run there, so a method that pairs a `PipeFunc` with a templated `PipeDocGen` runs its function in a sandbox that has no document generation plugin installed, and a sibling step naming files of a tree the sandbox never receives costs nothing either.

A crate carries no file of the method either. It names the method tree each pipe's bundle belongs to by the tree's digest and the bundle by its tree path (`LibraryCrate.tree_bundles`), so a pipe built from a crate resolves a file its bundle names lexically, joined to the bundle's tree path, and reads nothing: the pre-validated crate's load reads no file, and a workflow may load it. A load that validates the crate builds a pipe as a member of its tree when a library of this process holds the tree under the digest the crate names, so a `PipeDocGen` step's HTML template file is read for its checks and the crate reaches the verdict its bundles reached; where no library holds the tree, such a step is refused (`PipeDocGenTemplateFileUncheckedError`) rather than passed with its template unchecked. The process running a transported `PipeFunc` call writes the call's tree out, with none of its bundles, and builds the called step in it (`load_from_crate(written_pipe_trees=…)`, keyed by the step's pipe ref), from a crate restricted to that step, so no other step is built there at all. The leaf that uses a file reads it through the method file store, by the tree's digest and under the run's read scope (see [Distributed Content Generation](distributed-content-generation.md)). The crate's fingerprint keeps its role as the semantic identity of the method's concepts and pipes and ignores the trees: the digest changes with any byte, the fingerprint only with meaning, and a run's `RunMetadata` records both.

A crate carries no method package the library depends on, so a structure field typed by a dependency's concept cannot be resolved on the worker. A crate load therefore never refuses a structure class it could not complete, whichever the flag: the refusal of a field naming a concept that cannot be found belongs to the load from bundles, which resolves the dependencies first, and the submitter's library went through it. Such a class fails only if a run on the worker uses it, as would the dependency's own pipes, which the crate does not carry either.

---

## Deferred hydration

### The chicken-and-egg problem

A host runtime's data converter deserializes a payload (a job input, a return value) before any bundle code has run — but reconstructing a typed `WorkingMemory` needs the bundle's dynamic concept classes registered, and those only get registered when the `LibraryCrate` is loaded *inside* the job. Two deserialization gaps follow:

1. **Input** — the `PipeJob` input contains `WorkingMemory` whose dynamic classes don't exist yet on the worker.
2. **Output** — a nested job's `PipeOutput` return value contains `WorkingMemory` with dynamic classes, and the parent's data converter typically runs outside the job's scope, so it can't reach the per-job class registry.

### The solution: carry working memory raw

Both `PipeJob` and `PipeOutput` carry a `working_memory_raw` field — a plain JSON dict — alongside the typed `working_memory`. The raw dict needs no class resolution to cross a boundary, which decouples transport from class registration.

The raw dict still crosses a host runtime's data converter as kajson JSON, and kajson keeps every key of a dict as data. A content whose own keys are named `__class__`, `__module__` or `__kajson_escaped__`, such as a `Composite` component or a key of a `JSON` content's object, travels with those keys moved into one `__kajson_escaped__` entry, a list of `[key, value]` pairs that the decoder puts back, so it comes back as it was written. The class marker kajson writes for an object always names the object's own class.

A working memory therefore has two shapes. In memory, a `Stuff` holds a resolved `Concept` — the runtime's own subclass of the protocol's `ConceptAbstract`, carrying the `description`, the `structure_class_name` and the `refines` the standard keeps in the library a method loads. On the wire, a stuff *names* its concept: every dump — `model_dump`, `smart_dump`, `dump_for_transport`, the `working_memory.json` a run saves, the runner's `PipeOutput` response — emits `{"stuff_code": …, "stuff_name": …, "concept": "<domain>.<Code>", "content": …}`, the form the MTHDS [CLI I/O contract](https://mthds.ai/latest/spec/cli-io-contract/) requires, because `StuffAbstract` serializes `concept` as the ref string. The definition never leaves the runtime, so no dump can be typed from itself alone.

**Only the transport dump is written to be read back.** The dumps name the concept in the same way but do not write the content in the same way. `dump_for_transport` writes a list as a plain JSON list whose items each carry the `__pipelex_class__` and `__pipelex_module__` markers of their class, and puts the same markers on the components of a `Composite` and on a single content under `Anything`. `hydrate_working_memory` is written for that form: it resolves each ref through the concept library the method loaded, the same way the input side resolves an input envelope's `concept`, and rebuilds the typed contents. `model_dump`, `smart_dump` and the runner's response write a list as an object, `{"items": […]}`, and carry no marker. Given such a dump, the hydrator takes that object for a single content: a list of a structured concept fails with a `PipeJobError` when the concept has a required field, and otherwise comes back as one content with every field empty, its items dropped without an error; most contents under `Anything` are refused, and the components of a `Composite` come back as plain dicts and lists. A single content of a concept that names its class does hydrate, because both forms write it alike, but that is not a promise about the rest of the dump.

A saved `working_memory.json` is a record of what the run held, for people and tools to inspect, and it is not meant to be read back into a working memory: nothing in the runtime does so. A local `pipelex run` saves the `smart_dump` form, so a list of a structured concept in its file does not read back through `hydrate_working_memory`. The delivery executor saves the `smart_dump` form too, unless the run's output reached it raw across a process boundary: it then saves that dict without its class markers, so a list is a plain JSON list, but nothing names the class of a content under `Anything` or of a `Composite`'s components, and most of those cannot be rebuilt from the file. `pipelex run --hosted` saves the working memory the API answered, which on the hosted platform is the delivery executor's file. A reader of the file therefore cannot assume either way of writing a list.

**This runtime emits and resolves `<domain>.<Code>` only.** The standard also defines `<package_address>::<domain>.<Code>`, the spelling for a concept a *dependency package* contributes, and nothing here writes it or accepts it — that form is not implemented yet. The gap is closed on the reading side rather than on the writing side, by the one rule both readers share, `ConceptProviderAbstract.resolve_wire_concept_ref`: a bare ref is matched against every key the concept library holds for that spelling — the host/native entry keyed by the ref itself, plus each `<alias>-><domain>.<Code>` entry a dependency landed under (`ConceptLibrary.add_dependency_concept`, where the alias is the whole package address on the live route). One candidate resolves, none raises naming the ref, and **more than one raises naming every key that matched**, because a bare ref genuinely cannot say whether the host's `scoring.WeightedScore` or a dependency's was meant, and binding one package's definition to another package's data is a silent data fault rather than a failure. Enumeration is why `list_concept_keys_for_ref` sits on the provider abstraction at all: resolution alone cannot distinguish "one match" from "two".

- **Input dehydration** — before dispatch, the working memory is moved into `working_memory_raw` (a plain dict produced by `WorkingMemory.dump_for_transport()`, which stays in open core at `pipelex/core/memory/working_memory.py`). After the worker loads the crate, the job's entry point hydrates the raw dict back to a typed `WorkingMemory`, inside the job's scope.
- **Output dehydration** — before a nested job returns, its working memory is dehydrated to `working_memory_raw`. A **parent job** that consumes the nested output (a controller combining branch results — PipeParallel, PipeBatch) rehydrates it on receive, inside its **own already-loaded scope**: the parent's library carries the same crate (checked by fingerprint via `is_crate_loaded`), so hydration rebinds the nested output to the parent's own dynamic classes — the identity the parent's models reference. **Delivery** workers never load the crate — they render from the raw dict, only best-effort hydrating the main stuff via globally registered classes (falling back to a generic dict render when the class isn't registered), so they stay crate-free. The **top-level submitter** rehydrates too, opening a fresh scoped library when it hasn't loaded the crate itself.

The worker-side hydration helper (`pipelex/runtime_bridge/primitives/hydration.py`) is open core: it iterates the raw dict, resolves each stuff's concept ref through the concept library of the current library — `load_from_crate` having run first, so the crate's concepts are declared and its dynamic classes registered — uses `StuffContentFactory` to rebuild typed content from the registered classes, and preserves aliases. A name found in both `root` and `aliases` is still an alias, which reads the value stored in `root`: a pipe that reads a list without its gaps leaves each alias of the list one with them, until it has run (`WorkingMemory.hand_over_without_gaps`). A stuff whose `concept` is not a ref string, names a concept the library does not hold, or names a spelling the library holds more than once, fails the hydration with a `PipeJobError`. A current library is **not** a precondition, because a caller legitimately has none: `Pipelex.make()` sets no current library, and the transport boundary's `scoped_library_for_crate(None, …)` is a documented no-op that falls back to the active class registry. With no library, hydration resolves the native refs from the pinned native set and refuses anything a bundle declares, naming the stuff — the same answer the delivery executor's best-effort local hydration gives, which likewise resolves a native ref from the pinned native set with no library and falls back to the raw render for anything else, since a delivery worker never loads the crate. That reader treats an ambiguous ref as "not known here" too — a logged warning naming the colliding keys and a raw render — because rendering a result must never fail a delivery. It also guards against cross-exec class-identity mismatches (`_validate_as_known_class` round-trips items through `model_dump()`): the dynamic classes a worker re-execs from the crate are new Python identities sharing a name with whatever a data converter eagerly rebuilt, and a naive `model_validate` would reject the older instance.

### Boundary-by-boundary (backend-neutral)

| Boundary | Direction | What crosses | Hydrate on receive? |
|----------|-----------|--------------|----------------------|
| Submitter → top worker job | input | `PipeJob` (`working_memory_raw` + `library_crate`) | Yes — worker loads crate, then hydrates in scope |
| Parent job → nested job | input | Same `PipeJob` shape (crate re-loaded idempotently) | Yes — in the nested job's own scope |
| Nested job → parent | output | `PipeOutput` (`working_memory_raw`) | Yes — in the parent's own scope, whose library already carries the crate (fingerprint match), so branch instances rebind to the parent's class identities |
| Parent job → delivery | result arg | `PipeOutput` (`working_memory_raw`, no crate) | **No** — delivery renders from raw, best-effort local hydration of the main stuff using only globally registered classes |
| Top worker job → submitter | output | `PipeOutput` (`working_memory_raw`) | Yes — the submitter rehydrates, opening a fresh scoped library if a crate is available |

Because delivery renders from the raw dict (`pipelex/pipe_run/delivery_executor.py` branches on which field is populated), a delivery worker never needs the crate loaded — which is the precondition for true distributed execution. Dynamic concepts lose typed rendering on the delivery worker (a generic field-walking fallback still produces readable JSON/HTML), but the worker stays crate-free.

### A content crosses into a leaf as its native class

A step's content-generation leaf receives an assignment rather than a job: what one model, transcriber or converter call needs, which a host runtime carries to an activity through the same kajson data converter. It carries no crate, and a worker decodes it before it loads anything of the run's method, so its decode resolves only the classes the wire packages and the process's global class registry hold. A content that sits in an assignment as it is therefore has to be of a class every process knows.

A concept that refines a native one, such as `[concept.DamagePhoto] refines = "Image"`, gets a content class the concept factory generates for the run, a subclass of the native class (`ImageContent`) named `<domain>__<Concept>`, registered only in the run's own registry. An instance of it encoded as it is would name that class, and the leaf's decode would fail with `Class '<domain>__<Concept>' not found`. So every leaf boundary field typed as a native content class carries its value as an instance of exactly that class, rebuilt from the native class's fields by `native_content_of` (`pipelex/core/stuffs/native_content.py`) in a validator on the field: the images a prompt registered (`PromptFileRegistrations.images`), the recording a transcription or an audio conversion reads (`TranscriptionAssignment.audio`, `AudioConversionAssignment.audio`), and the values an input contract check carries (`InputContractSlot.values`, through `_checked_value_of`, which rebuilds a number with the same helper and keeps a text's value or reference alone, since a loaded text holds its value in a private attribute). Nothing is lost: a refining concept declares no fields of its own, since `refines` and `structure` are mutually exclusive, and the leaf reads only the native fields, a prompt's image by its URL and registry index, a recording by its URL, MIME type and filename. The working memory a prompt renders against needs no such rule, since it crosses as a `TransportedMemory` typed again from the crate's concepts on the far side.

!!! note "Where the transport prep lives"
    Moving working memory into `working_memory_raw` for a job, dehydrating a result before return, and the submitter-side rehydration are cross-process plumbing, and are **not** part of open core. The *raw field itself*, `dump_for_transport`, and the worker-side hydration helper stay **open core**, because they are host-agnostic and are also exercised by the open `pipelex-api` runner.

---

## Per-call scoping

A single process may handle many concurrent jobs — and, in a server, many concurrent requests that are not jobs at all. If two of them define a concept named `Result` with different fields, they must not share a `ClassRegistry` or `Library`: structure classes are registered under a name key, so the second registration overwrites the first and the two silently swap schemas and output types. The isolation is therefore structural rather than something a caller opts into — every `Library` the manager opens carries its own registry:

1. **ClassRegistry** — `library_manager.open_library()` attaches a fresh `ClassRegistry` to every library it creates, pre-seeded from the global registry (which holds the base classes from `PIPELEXPATH`). A load's dynamic classes register there, never in the global registry, and no caller can forget to ask for it.
2. **Library** — a fresh `Library` (`library_manager.open_fresh_library()`), set as current via a `ContextVar` keyed by the run id. Run-id keying (not job/workflow id) is deliberate: a reused workflow id across retries/resets could otherwise let a closed predecessor's cleanup tear down a live successor's library on the same worker.
3. **Lookup chain** — `hub.get_class_registry()` reads the `ContextVar`, returns the scoped library's registry, and falls back to the global registry when no library is set (e.g. a data converter running outside the job scope — which is exactly why output uses deferred hydration).
4. **Cleanup** — `library_manager.teardown(library_id)` drops the library and its registry; the `ContextVar` is reset. No manual GC needed.

One consequence is worth stating for host code: a structure class registered while a library is current lands in *that library's* registry and is gone when it is torn down. A Python structure class that every load should see must be registered before any library is opened — which is what importing it at boot, or loading it from a library directory into the library that uses it, already does.

The class-registry accessor and its library scoping (`pipelex/runtime_hub.py`, `pipelex/system/registries/class_registry_access.py`, `pipelex/interpreter_hub.py`, `pipelex/libraries/library.py`, `pipelex/libraries/library_manager.py`) is open core — the same machinery serves direct execution, the open runner, and any host-runtime plugin.

---

## Where open core ends

The boundary types and the host-agnostic helpers are **open** (source-available under the Elastic License 2.0, in the `pipelex` distribution):

| Concern | Open core (`pipelex`) |
|---|---|
| Boundary DTOs | `PipeJob`, `PipeOutput`, `LibraryCrate`, `runtime_bridge/payloads.py` |
| Serialization | `runtime_bridge/serialization.py` |
| Mode / delivery model | `orchestration_mode`, `DeliveryMode`, the orchestrator registry / SPI |
| Working-memory raw + dump | `working_memory_raw`, `WorkingMemory.dump_for_transport` |
| Worker-side hydration | `runtime_bridge/primitives/hydration.py` |

The cross-process *plumbing* that drives a pipe run across the boundary — the host-side bridge entry point, the transport-prep step, and the dispatch primitives (submitter rehydration, delivery, trace flush, scoped-library, pipe classification, and the submit-arg envelope) — is **not open core**. Pipelex's own host-runtime embedding is a commercial capability.

A third-party orchestrator compiles against the **open** surface only (the [Orchestrator SPI](./orchestrator-plugins.md#the-orchestrator-spi)); Pipelex's own host-runtime plugins (Temporal, Mistral Workflows) additionally build on the closed side.

---

## Next steps

- [Orchestrator Plugins](./orchestrator-plugins.md) — the orchestration-mode seam, the Orchestrator SPI, and the open/closed boundary in contract terms.
- [Pipe Routing & Execution](./pipe-routing-and-execution.md) — how PipeJobs are created and routed in direct and distributed modes.
- [Content Generation Across Boundaries](./distributed-content-generation.md) — how dynamic Pydantic models and large binary payloads cross a worker boundary.
- [Distributed Execution](../distributed-execution/index.md) — the user-facing capability overview, and the [workflow-orchestration offer](https://pipelex.com/products#durable-execution) (Temporal-backed durable execution, the Mistral Workflows integration).
