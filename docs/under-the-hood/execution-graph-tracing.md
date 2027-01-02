---
title: "Execution Graph Tracing"
description: "Capture pipeline executions as directed graphs for visualization and debugging — render with Mermaid or ReactFlow backends."
---

# Execution Graph Tracing

Pipelex captures pipeline executions as directed graphs for visualization and debugging. The `pipelex/graph/` module provides tracing infrastructure, a canonical data model (GraphSpec), and multiple rendering backends (Mermaid, ReactFlow).

---

## Design Principle

Pipeline executions form implicit graphs: pipes call other pipes, data flows between them. The graph module makes this structure explicit:

1. **Trace at runtime**: Instrument pipe execution to capture nodes (pipes) and edges (relationships)
2. **Store canonically**: GraphSpec is a versioned, renderer-agnostic JSON model
3. **Render as needed**: Transform GraphSpec into Mermaid diagrams or ReactFlow visualizations

```
Pipe Execution → GraphTracer → GraphSpec → Renderers → HTML/Mermaid
```

!!! info "Non-Intrusive Design"
    Graph tracing is opt-in. When disabled, a no-op tracer is used with zero overhead. The tracer is injected via `TraceContext` in `JobMetadata`, not global state.

---

## Usage Variants

| Scenario | CLI | API | Result |
|----------|-----|-----|--------|
| Generate execution graph | `pipelex run pipe my_pipe --graph` | `PipelexMTHDSProtocol(execution_config=...).execute(...)` | GraphSpec JSON + HTML viewers |
| Force include full data | `--graph --graph-full-data` | `data_inclusion.stuff_json_content=True` | Each value recorded once in `GraphSpec.stuff_data` |
| Force exclude data | `--graph --graph-no-data` | The stuff and error `data_inclusion` flags → `False` (`pipe_and_concept_registry` unaffected) | Previews only |
| Dry run with graph | `--dry-run --graph` | `PipelexMTHDSProtocol(pipe_run_mode=PipeRunMode.DRY, execution_config=...)` | Graph of mock execution |

!!! info "JSON Data Included by Default"
    The default configuration includes the serialized data in graphs: `stuff_json_content`, `error_stack_traces` and `pipe_and_concept_registry` are `true`. The graph records that JSON content of each traced input or output, once per value, in its `stuff_data`, and nothing else — the text and HTML renderings a run used to build for every one of them are gone, because they cost a render on the execution path, growing with text volume times nesting depth, and only the Mermaid viewer read them. `--graph-full-data` turns the data flags on and `--graph-no-data` turns them off, overriding project-specific settings; `pipe_and_concept_registry` is set only via config.

---

## Interfaces

### CLI Commands

```bash
# Run pipeline and generate graph
pipelex run pipe my_pipe --graph

# Include full serialized data
pipelex run pipe my_pipe --graph --graph-full-data

# Exclude data (previews only)
pipelex run pipe my_pipe --graph --graph-no-data

# Dry run with graph tracing
pipelex run pipe my_pipe --dry-run --graph --mock-inputs
```

### API

```python
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.system.pipe_run_mode import PipeRunMode

# Execute with graph tracing via config
runner = PipelexMTHDSProtocol(
    execution_config=config.with_execution_overrides(generate_graph=True),
)
response = await runner.execute(
    pipe_code="my_pipe",
)
pipe_output = response.pipe_output

# Dry run with graph: the same runner in DRY mode with mock inputs — no separate code path.
dry_runner = PipelexMTHDSProtocol(
    pipe_run_mode=PipeRunMode.DRY,
    execution_config=config.with_execution_overrides(generate_graph=True, mock_inputs=True),
)
response = await dry_runner.execute(pipe_code="my_pipe")
graph_spec = response.pipe_output.graph_spec
```

!!! tip "Dry run from MTHDS content"
    To dry-run an entire bundle straight from MTHDS content and get back a `GraphSpec`, use `dry_run_pipeline(mthds_contents=...)` (`pipelex/pipeline/dry_run_pipeline.py`) — the shared entrypoint behind the CLI graph commands, which wires the same DRY-mode runner for you. It owns its graph transport (a scoped in-memory event log), so it produces the graph regardless of the host's `tracing_config` and never writes trace files as a side effect.

### Outputs

| Output | File | Purpose |
|--------|------|---------|
| `graphspec_json` | `graphspec.json` | Canonical graph representation |
| `graphspec_json` | `pipe_io_contracts.json` | The graphspec's companion: each pipe's I/O contract, keyed by `pipe_ref` |
| `graphspec_json` | `input_form.json` | The graphspec's companion: each pipe's input-form descriptor |
| `graphspec_json` | `output_form.json` | The graphspec's companion: each pipe's output-form descriptor |
| `mermaidflow_mmd` | `mermaidflow.mmd` | Mermaid flowchart code |
| `mermaidflow_html` | `mermaidflow.html` | Standalone Mermaid viewer |
| `reactflow_html` | `reactflow.html` | Interactive ReactFlow viewer |

`graphspec.json`, and the graph embedded in `reactflow.html`, are written indented. Under a [work policy](work-policy-plugins.md) that refuses an indented text that long, at `structured_text`, the same JSON is written without indentation.

The three companions are the validation report's `pipe_io_contracts`, `input_form` and `output_form` under the standard's names: a graph carries every payload the run produced and nothing that says what those payloads are, and a graph viewer (`@pipelex/mthds-ui`'s `GraphViewer`) shows a data node's value only when it holds both the contracts and the output form for the producing `pipe_ref`. They are built once, at the end of `PipeRun.run` inside the run's own library window (the builders need the loaded library, which `PipelineRunner.execute` tears down before the CLI writes anything), over the run library's own pipes (the validated bundle and whatever `library_dirs` loaded beside it; a dependency package's pipes are keyed by alias in the library and described by no blueprint the host holds, so they are left out, as a validation of the bundle leaves them out), and carried on `pipe_output.pipe_io_artifacts` beside `graph_spec`; a failure of the builders, whatever its kind, is reported on `pipe_output.pipe_io_artifacts_error`, mirroring `graph_assembly_error`, and never fails the run: the build sits in the run's `finally` ahead of the delivery, so an exception escaping it would replace the run's outcome and skip the delivery of a run that completed. The build is gated by `describe_pipe_io` on the trace context, which the run setup derives from `graphspec_json` and `reactflow_html`, since the [ReactFlow page](#reactflow-html) embeds them too, and which validate's own graph dry run turns off since validate already built the artifacts for its report. Every writer that serializes the graphspec writes them beside it: `save_graph_outputs_to_dir` for the CLIs, the delivery executor for a hosted results prefix. The files follow the `graphspec_json` inclusion flag, so a run that asks for no graphspec writes none of them, and a written graphspec owns the three names beside it: when the run carries no artifacts, a companion left by an earlier run in the same directory is removed, with a warning naming it, rather than paired with the new graph. The agent CLI, which always writes a graphspec with `--graph`, applies that inclusion before the run so the companions are built in the window rather than lost to a render-time override. Their bytes are those of the projection fixture corpus for the same bundle, since both go through `render_pipe_io_artifact_files` (`pipelex/core/pipes/pipe_io_artifacts.py`). The `pipe_io_artifacts` field crosses the SPI payload as `pipe_io_artifacts_dump`; so the synchronous `/execute` response and a hosted run's results prefix carry the description too: a Temporal worker builds the artifacts in the crate's own window. `pipelex run --hosted` writes the three files beside the `graphspec.json` it saves.

---

## Architecture

```mermaid
flowchart TB
    subgraph EXECUTION["Pipeline Execution"]
        direction TB
        PIPE["PipeAbstract.run_pipe()"]
        JOB["JobMetadata"]
        PIPE --> JOB
    end

    subgraph TRACING["Graph Tracing"]
        direction TB
        MGR["GraphTracerManager<br/>(singleton)"]
        TRACER["GraphTracer"]
        CTX["TraceContext"]
        MGR --> TRACER
        TRACER --> CTX
    end

    subgraph MODEL["Canonical Model"]
        direction TB
        SPEC["GraphSpec"]
        NODE["NodeSpec"]
        EDGE["EdgeSpec"]
        IO["IOSpec"]
        SPEC --> NODE
        SPEC --> EDGE
        NODE --> IO
    end

    subgraph ANALYSIS["Pre-computed Analysis"]
        direction TB
        GA["GraphAnalysis"]
        TREE["containment_tree"]
        STUFF["stuff_registry"]
        GA --> TREE
        GA --> STUFF
    end

    subgraph RENDER["Renderers"]
        direction TB
        MF["MermaidflowFactory"]
        RF["ReactFlow HTML Generator"]
        MF --> HTML1["Mermaid HTML"]
        RF --> HTML2["ReactFlow HTML"]
    end

    JOB --> CTX
    CTX --> TRACER
    TRACER --> SPEC
    SPEC --> GA
    GA --> MF
    GA --> RF
```

---

## Core Components

### GraphSpec

The canonical, versioned data model for execution graphs. Designed for JSON serialization and renderer-agnostic storage.

```python
class GraphSpec(BaseModel):
    graph_id: str
    created_at: datetime
    pipeline_ref: PipelineRef
    nodes: list[NodeSpec]
    edges: list[EdgeSpec]
    usage: GraphUsageSpec | None
    meta: dict[str, Any]
    pipe_registry: dict[str, dict[str, Any]]
    concept_registry: dict[str, dict[str, Any]]
    stuff_data: dict[str, IOData]  # Each distinct value of the run, once, by stuff digest

    def to_json(self) -> str:
        return self.model_dump_json(by_alias=True, indent=2)
```

`usage` (and its per-node counterpart `NodeSpec.usage`) carries the run's inference usage attributed to graph position — see [Per-node Usage Attribution](per-node-usage-attribution.md) for the three usage states and the invariants a consumer must branch on.

`meta.format` is always `"mthds"` on newly emitted Pipelex graphs. `meta.mode` records provenance for renderers and shared tooling: Pipelex execution graphs emit `"dry"` for dry-run/mock execution and `"live"` for real execution. The shared renderer also accepts `"static"` for graphs produced by a static MTHDS graph builder.

`stuff_data` holds each distinct value the run recorded, once, keyed by the digest of the stuff holding it. A node's io items carry no `data` of their own: an item refers to its value through its `digest`, so a value that every step of a sequence reads is recorded once however many steps read it, and a reader looks a stuff's value up as `stuff_data[item.digest]`. A list with missing items is recorded with the absence document of each, the pipes that read or gave it as `X[]`, without them, included. `GraphSpec` refuses a node io item that carries `data`. The table is empty when `stuff_json_content` is off. See [IOSpec Data Capture](#iospec-data-capture) for how the builders fill it.

A value too large for the DynamoDB events table is left out of the graph, marked with its size, and never drops its node (see [Event-Log Transport and the Scoped Override](#event-log-transport-and-the-scoped-override)). The size is that of the JSON the value serialized to, in bytes, and a consumer shows it as too large to record rather than showing nothing:

- When no event carried a value, every io item naming its digest has `extra["data_omitted_bytes"]`, set to the size, whichever node recorded the stuff first, and the value is missing from `stuff_data`. A value left out of one event and written beside it, or carried by a later one, is in `stuff_data`, and no item is marked. A dry run's outcomes give one digest several values in turn: when the last one was left out, its item and the items reading it are marked, although `stuff_data` holds an earlier one. A marked item's `name`, `concept`, `content_type`, `preview`, `size`, `digest` and `multiplicity` are kept, so the node's data edges are intact.
- A node's `execution_data` loses the key of each value left out, such as `rendered_user_prompt`, and gains `execution_data["omitted_bytes"]`, which maps each removed key to its size; its small values, such as `resolved_model`, are kept.

#### The Registries' Meaning Facts

`pipe_registry` holds one entry per pipe the run traced, keyed by its `domain.code`, and `concept_registry` one entry per concept those pipes read or wrote, keyed by its `domain.Code`. Beside what identifies a pipe or a concept, the entries carry the meaning facts the method already states, so that a renderer, such as mthds-ui's flowchart, reads them from the GraphSpec rather than reconstructing them from the method's text. mthds-ui's static builder emits the same members from the `.mthds` text, so a graph drawn from a run and a graph drawn from a method's text say the same thing.

**A member is absent when the method states nothing for it**: never `null`, never an empty table and never an empty list. A method that states no hint, no unit and no choice produces exactly the GraphSpec it produced before these members existed.

An input slot's entry, `pipe_registry[<pipe ref>].inputs[<slot name>]`, keeps its existing members (`concept`, `multiplicity`, `presence` and the slot's contract facts) and gains:

- `hints`: the slot's hints table, string to string, as the method writes it in the slot's expanded form (`inputs = { subject = { concept = "Text", hints = { role = "subject", intent = "scan" } } }`). Unknown keys and words are kept as written. The keys are sorted, the canonical order every serialization of a hints table uses, since their order carries no meaning. Absent when the slot has none, which is always the case for a slot written as a bare concept.
- `file_formats`: the slot's effective [file formats](../building-methods/concepts/file-formats.md), in declared order: its own list, or else its concept's effective list. Absent when neither states one. The pipe's output entry carries its effective list the same way.

A pipe's entry, `pipe_registry[<pipe ref>]`, also gains the pipe's own `action` and `hints` table (sorted by key), each absent when the pipe states none, and the pipe's node carries its `action` beside its `activity`, as does the trace event that starts the node.

A concept's entry, `concept_registry[<concept ref>]`, keeps its existing members (`code`, `domain_code`, `description`, `structure_class_name`, `refines`, `json_schema`, and `source` when known) and gains:

- `hints`: the concept's own hints table, as the method writes it. Absent when it has none. The hints it inherits along `refines` are its bases', and are not repeated here.
- `unit`: the concept's unit as the engine resolves it: the one it declares, or else the one it inherits along `refines`, the nearer declaration winning. Absent when neither it nor any of its bases declares one.
- `file_formats`: the concept's effective file formats, in declared order: the list it declares, or else the one it inherits along `refines`, the nearer list winning whole. Absent when neither it nor any of its bases declares one.
- `fields`: one entry per field of the concept's structure that states at least one of the facts below, keyed by field name, in declaration order. A concept that refines a structured concept has its base's structure, so its `fields` are its base's. Absent when no field states anything. Each entry holds:
    - `hints`: the field's hints table, as the method writes it. Absent when it has none.
    - `unit`: the field's unit as resolved for that field: its own `unit`, or else, for a `concept` field, the resolved unit of the concept it holds, since a field's own unit replaces its concept's. Absent when neither gives one.
    - `file_formats`: the field's effective file formats: its own list, or else, for a `concept` field, the effective list of the concept it holds. Absent when neither gives one.
    - `choices`: present whenever the field declares `choices`, one object per option in declaration order: `{"value": "<the option>"}`, plus `label`, `description` and `tone` each when the method gives it. An option written as a bare string is its `value` alone.

A field's bounds stay in the concept's `json_schema`, and a condition's outcome words stay in the condition's own `pipe_registry` entry, as `outcome_words` and `default_outcome_words`: neither moves into these members.

A concept entry with every fact stated reads:

```json
{
  "code": "Verdict",
  "domain_code": "screening",
  "description": "A verdict on a candidate",
  "structure_class_name": "screening__Verdict",
  "refines": null,
  "json_schema": {"...": "..."},
  "hints": {"part": "outcome"},
  "fields": {
    "summary": {"hints": {"part": "evidence"}},
    "salary": {"unit": "EUR"},
    "level": {
      "choices": [
        {"value": "strong", "label": "Strong", "tone": "positive"},
        {"value": "weak", "description": "Not enough experience"},
        {"value": "unknown"}
      ]
    }
  }
}
```

The runtime computes a concept's facts once, when its library loads (`pipelex/core/concepts/concept_meaning_facts.py`), and every producer of the GraphSpec copies them from the same registry entries: the dry run and the live run serialize them in `PipeAbstract`, and the distributed rebuild, `GraphSpecAssembler`, takes them from the trace events whole. An event too large for the DynamoDB events table loses its registry entries as a whole (see [Event-Log Transport and the Scoped Override](#event-log-transport-and-the-scoped-override)), never one fact of them.

Each builder takes the mode from the run itself, never from a default. The in-process tracer takes the `run_mode` its opener states. The assembler takes the `mode` its events state: it is given no mode of its own, and it refuses, with `TraceEventModeError`, a set of events that states more than one mode, which holds more than one run, and an empty set, which states none. `assemble_tracing` records that refusal as the run's `graph_assembly_error` and keeps the run's usage.

### Node Types

| NodeKind | Description |
|----------|-------------|
| `PIPE_CALL` | Generic pipe invocation |
| `CONTROLLER` | PipeController (Sequence, Parallel, etc.) |
| `OPERATOR` | PipeOperator (LLM, Extract, etc.) |
| `INPUT` | Pipeline input node |
| `OUTPUT` | Pipeline output node |
| `ARTIFACT` | Generated artifact |
| `ERROR` | Error node |
| `BINDING` | A PipeSequence binding step, `{ from = "invoice.total", result = "total_amount" }`: its `pipe_code` is the `from` path and its `pipe_type` is `BindingStep`; its input is the root's stuff and its output the stuff it binds, so DATA edges run from the root's producer to the binding and from the binding to every step reading the result |

### Edge Types

| EdgeKind | Description |
|----------|-------------|
| `CONTROL` | Execution flow between pipes |
| `DATA` | Data flow (stuff passed between pipes) |
| `CONTAINS` | Parent-child containment (controller → children) |
| `SELECTED_OUTCOME` | From a live `PipeCondition` to the pipe of the outcome it chose, labelled with the outcome-map key the value matched, unlabelled when the default outcome was taken. Both builders derive it from the condition's `condition_resolved` event and the start of the chosen pipe (see [Decisions at Decision Time](#decisions-at-decision-time)) |
| `BATCH_ITEM` | Batch fan-out: input list → item extracted for each batch iteration, labelled with the item's place among those the batch reads. A batch reading as `X[]` a list with missing items counts the items that exist, while the graph records the list with its gaps |
| `BATCH_AGGREGATE` | Batch fan-in: item outputs → aggregated output list, one edge per branch, also when the branch gave a list whose items the output list holds. Also the one value → the list of one item a `PipeCondition` or a `PipeSequence` makes of it |
| `PARALLEL_COMBINE` | Branch outputs → combined output in PipeParallel |

Every `EdgeSpec` also carries an `optional` boolean (default `false`). On a `DATA` edge it marks that the producer's output is declared optional (`?` or `??` presence marker) — the value flowed on this run but may be absent on others. Renderers can use it to draw the edge distinctly (e.g. dashed).

### Node Status

| NodeStatus | Description |
|------------|-------------|
| `SCHEDULED` | Not yet started |
| `RUNNING` | Currently executing |
| `SUCCEEDED` | Completed successfully |
| `FAILED` | Execution failed. The run may still be completed: a failure tolerated by an output declared `??` leaves its node failed |
| `SKIPPED` | Lifted (skipped) because a plain input resolved absent — a successful outcome, not an error |
| `CANCELED` | Canceled before completion |

A `SKIPPED` node also carries `skip_reason` (a human-readable sentence naming the absent input, e.g. `skipped because input 'source' is absent`). A lifted pipe with a plural output still writes a real empty-list value, so its node registers that output and downstream `DATA` edges resolve normally; a lifted singular output is a recorded absence with no output spec.

A failed node's `error` is the [problem document](error-model.md#the-problem-document) of the error that ended it, in the caller view, since the graph is read by whoever reads the run: the code, its sentences rendered from the parameters a caller may read, and never the error's own message. Its `location` names the node's own pipe and that pipe's path from the entry pipe, whatever pipe below it the failure happened in, so each failed node of a nested failure is located at itself while all of them carry the root fault's code. The problem is the error's own, whose code is the one its cause chain resolves to, the code the run fails with: an error that takes its cause's code, such as the `PipeRunError` a step wraps its failure in, carries its root fault's code, and an error that implies its code, such as an inference error built with a category, keeps the code it implies. When the fault deciding that code is a carrier, below the error, of a problem recovered across a transport boundary, a step run on a far worker or in a sandbox, the node reports that recovered problem as the pipe router does (`located_problem()` in `pipelex/pipe_run/located_failure.py`), so it records `pipe.function_raised` for a function that raised in a sandbox, never its carrier's `runtime.unexpected`: the node reads the code the run fails with. An exception that is not a Pipelex error records `runtime.unexpected`. Beside it, `error_stack` holds the stack trace of the error when the graph's data inclusion asks for it, capped at `MAX_STACK_LENGTH` (`cap_error_stack()`) both on the node and on the `PipeEndErrorEvent` that every trace subscriber reads before any node is built. Since a traceback runs from the outermost frame to the innermost and ends on the exception line, the cap keeps a traceback's innermost frames, the frame that raised and what it raised, behind a `[outer frames cut]` line that says the outer frames were dropped. A failed node above the failing pipe records a chain, the root fault printed first and the router's located error that wraps it last, so the cap keeps the innermost frames and the exception line of both ends of the chain, drops its middle exceptions first, behind a `[chained exceptions cut]` line, and cuts an exception's message short, ending on `... [message cut]`, only when the message alone would crowd its frames out. An exception that was never raised, such as a cause Temporal rebuilds from a remote failure, prints no frame, so it keeps the start of its message, its class included.

**The graph a completed run returns holds no stack trace.** Its failed nodes are failures an output declared `??` tolerated: the pipe that failed, and every pipe between it and the one that tolerated it. Each keeps its `error`, and has no `error_stack` whatever the data inclusion asks for, since a stack trace quotes the exception's own text and whoever reads a completed run's result is given the caller's view of the failure alone. A node is recorded as failed before anybody knows whether a pipe above it tolerates the failure, so the stack traces are taken out when the run has completed and its graph is assembled (`assemble_tracing()`, over `GraphSpec.without_error_stacks()`), for a run in this process and for a hosted one, and so are absent from every file the CLI or a delivery writes from that graph. The trace events, written as the pipes end, keep them in the run's trace store, which only its operator reads: a graph assembled from the events of a failed run with `GraphSpecAssembler` has them, those of a failure it tolerated on the way included, and a host that shows trace events to a caller leaves `error_stack` out. A host that puts a graph of its own on a completed run's output, such as the one its tracer closed with, calls `without_error_stacks()` on it.

Tracing never changes how a run fails: the problem is built while the pipe's error is on its way to the caller (`pipelex/graph/node_problem.py`), so when building it raises, the fault is logged as an error under the message `The problem of a failed pipe could not be built for its trace`, the node records `runtime.unexpected`, and the run fails with the pipe's own error.

### Node Paths

Every node that runs a pipe carries its `path`, the [invocation path](#invocation-paths) of that run of the pipe, which names it the same way in every run of the method, live or dry, on every engine. A binding step's node runs no pipe and has no path. The `node_id` stays the graph's own key, unique within one graph and different from one run to the next; the path is the name a reader joins the views of a run on.

A `node_id`, like an `edge_id`, names the attempt that minted it (`make_trace_id_prefix`, `pipelex/system/trace_context.py`). Each attempt of an execution numbers its nodes and edges from 0, so the id carries the whole [chain](#executions-and-their-attempts): `<graph_id>:<workflow_id>:attempt_<n>:node_<k>` for the run's own workflow, followed after the attempt by `:lineage_<16 hex digits>`, the start of the SHA-256 digest of its lineage's key, for a workflow another one dispatched. Two attempts of one workflow, and a workflow that two attempts of its dispatcher dispatched under the same name, therefore mint different ids, and a reader keyed on `node_id` never merges a lost attempt's failed node with the one its retry ran. The direct mode's one execution, in its first attempt, mints `<graph_id>:node_<k>`.

---

## Implementation

### Tracing Flow

```python
# 1. Manager opens tracer for pipeline run
manager = GraphTracerManager.get_or_create_instance()
trace_context = manager.open_tracer(
    graph_id=pipeline_run_id,
    data_inclusion=config.data_inclusion,
    pipeline_ref_domain="my_domain",
    pipeline_ref_main_pipe="my_pipe",
    run_mode=PipeRunMode.LIVE,  # required: whoever opens the trace states the run's mode
)

# 2. Context flows through JobMetadata to each pipe
job_metadata = JobMetadata(
    pipeline_run_id=pipeline_run_id,
    trace_context=trace_context,
)

# 3. Each pipe reports start/end to tracer
node_id, child_context = manager.on_pipe_start(
    trace_context=trace_context,
    pipe_code="extract_text",
    pipe_ref="my_domain.extract_text",  # names the entry pipe in every path; None for a binding step
    pipe_type="PipeExtract",
    node_kind=NodeKind.OPERATOR,
    started_at=datetime.now(timezone.utc),
    input_specs=[...],
)

# 4. On completion, report success with output
manager.on_pipe_end_success(
    lookup_key=trace_context.lookup_key,
    node_id=node_id,
    ended_at=datetime.now(timezone.utc),
    output_spec=IOSpec(...),
)

# 5. Manager closes tracer and returns GraphSpec
graph_spec = manager.close_tracer(trace_context.lookup_key)
```

### Event-Log Transport and the Scoped Override

Trace events travel through an `EventLogProtocol` backend (`pipelex/tracing/`): the tracer emits events into it during the run (write side, wired in `pipeline_run_setup`), and `assemble_tracing` reads them back after the run to build the `GraphSpec` and usage aggregates (read side, triggered from `PipeRun.run`). Both sides normally build their backend instance independently from `tracing_config` via `make_event_log` — NDJSON files or DynamoDB bridge the two instances through external storage.

A run's id may be chosen by its caller and submitted again once the run has ended, so the configured store can hold the events of several executions under one id. Each direct execution is therefore set up under an execution key the runtime mints (`PipelineFactory.make_execution_key`, `exec_<32 hex digits>`), which never leaves the runtime. It keys what the execution holds in this process: its library, unless the host names one, its graph tracer, which the trace context carries as its `tracer_key` and so its `lookup_key`, and its usage-event registration on the report delegate. Its events are written to the configured store with the execution key as their `writer_id`, so two executions of one id never share a store key, and the run's assembly (`read_run_trace_events` with the `writer_id` `PipeRun` passes) keeps that writer's events alone, so a run's graph and usage are its own whatever an earlier execution of its id left in the store. The run id still names the run everywhere it is reported: the events' `pipeline_run_id`, the `graph_id`, the node ids and the response. A scoped event log, described below, belongs to its scope and is read whole.

The DynamoDB backend (`pipelex/tracing/dynamodb_event_log.py`) writes each event as one item keyed by the run (`PK = PIPELINE_RUN#{pipeline_run_id}`, `SK = EVENT#{chain_digest}#{writer_id}#{sequence}`, see [Executions and Their Attempts](#executions-and-their-attempts)), and every item carries a `ttl` in epoch seconds, set to the time of the write plus `runtime.tracing.dynamodb.retention_days` (30 days by default). DynamoDB deletes an item once its `ttl` has passed, provided the table names `ttl` as its TTL attribute, so a run's events, which by default hold its full output data, are not kept forever. The retention counts from the write rather than from the event's own `timestamp`, and a Temporal replay that re-emits an event overwrites the same item, pushing its expiry back by no more than the time between the two writes. A reader that needs a run's events, such as the graph and usage assembly, must therefore read them within the retention. Only the items written by a version that sets `ttl` expire: an item an earlier version wrote has no `ttl`, so it stays in the table until it is deleted or given one.

Every event fits in its row. DynamoDB refuses an item over 400 KB, counted over its attribute names and values together, and an event recording full data can pass that: a start event carrying its inputs whole, an end event its output, or a `PipeLLM`'s execution data its rendered prompt. When an event's item would pass the backend's budget, `EVENTS_TABLE_ITEM_BUDGET_BYTES` (380,000 bytes, a margin under the limit), the backend writes a copy of the event with its bulky values left out, largest first, until the item fits (`TraceEvent.reduced_to_fit`), and logs one warning naming the event's kind and node, its size before and after, and what is in no row. The data values go first: an io item's `data`, an execution-data value, a condition's rendered value. The pipe and concept registry entries a start or end event carries (`pipe_data`, `concept_data`, `output_concept_data`) go only when the data values were not enough, and are emptied, so the graph has no registry entry for that pipe or concept. Each data value left out is marked with its size, as [GraphSpec](#graphspec) describes. The `data` left out of io items is then written in rows of its own, since no later event carries it again (see [IOSpec Data Capture](#iospec-data-capture)): one `stuff_data` event, or several when one row cannot hold them all, under the sort key of the event they come from followed by `#stuff_data#{rank}`. So a step reading several large inputs keeps each one that fits a row, and only a value too large for a row of its own is missing from the graph. The copy keeps the event's kind, ids, chain, sequence and timing, so it is written under the same key, a replay still overwrites its own row, and every reader of the raw rows keeps working. An event is never refused or dropped for its size, so every executed pipe is a node and its usage rolls up into its parents. What remains once every bulky value is left out is identifiers, codes and small numbers, which always fit; an event that still did not fit would be a bug in the event models, refused with `TraceEventTooLargeError` rather than sent to the table. The NDJSON and in-memory event logs have no such limit and keep every event whole.

The assembled usage rides back on `pipe_output.tokens_usages` (with any assembly failure on `usage_assembly_error`), which the sync `/execute` response returns directly. For delivery-enabled runs (a storage target set), the delivery executor (`pipelex/pipe_run/delivery_executor.py`) also persists it as a `tokens_usages.json` result artifact — `{"tokens_usages": [...], "usage_assembly_error": null}` — next to `working_memory.json`, the `main_stuff.*` renders, and the graph outputs (`graphspec.json` with its three companions `pipe_io_contracts.json`, `input_form.json` and `output_form.json`, see [Outputs](#outputs)), so a durable client polling result files gets the same usage records a sync caller does. The artifact is written unconditionally on every successful result delivery: explicit nulls mean usage assembly was off for that run. A failed run stores no result files at all, so an absent `tokens_usages.json` means either the run failed or it was delivered before the artifact existed — tell those apart from the delivery status, not from the file's presence.

For fully in-process runs, `pipelex.runtime_hub.scoped_event_log` pins one shared instance for both sides instead:

```python
from pipelex.runtime_hub import scoped_event_log
from pipelex.tracing.in_memory_event_log import InMemoryEventLog

with scoped_event_log(InMemoryEventLog()):
    response = await runner.execute(...)  # graph assembles in memory
```

Semantics:

- The override is ContextVar-scoped (mirrors `scoped_pipe_router`), so concurrent runs with separate scopes never cross-contaminate, and the prior value is restored on exit.
- A set override **implies tracing-enabled**: it is honored even when `runtime.tracing.is_enabled` is `False`, on both the write side and the read side's early-return.
- **Usage events honor it too, ahead of every other route.** `ReportingManager` writes a usage event emitted in the scope into the scoped instance and nowhere else: not into an event log registered with `set_event_log`, and not into the per-process runner fallback, even inside an isolated sub-execution (an activity, as the [isolated-execution probe](orchestrator-plugins.md#the-isolated-execution-probe-slot) reports it), where an emission otherwise always takes the fallback. The event names the run of the job's own metadata, as on the fallback, and the gate on the trace context's `emit_usage_events` still applies. This is what lets code running a leaf inside an activity capture that leaf's usage: it scopes a fresh `InMemoryEventLog` around the leaf, reads the usage events back and returns them with the activity's result. Each leaf's log needs a `writer_id` of its own, such as the activity's id: the leaves of one workflow attempt share its chain and each fresh log numbers its events from zero, so two leaves writing as `primary` would collide on the store key once their events meet in one log, which keeps only the first. It is how a backend with no shared tracing store, such as Mistral Workflows, can collect a run's usage: the run adds each leaf's returned events to its own in-memory log, so the run's usage is a function of the results its history records, and a replay rebuilds it. With no override set, a usage event goes to the event log registered for its run outside an isolated sub-execution, and to the runner fallback inside one or when none is registered.
- Lifecycle: the read side does not `close()` the scoped instance and the machinery never calls `cleanup()` on it — but the write-side tracer DOES call `close()` on its event log at teardown, before the read side assembles. A scoped event log's `close()` must therefore be idempotent or a no-op (as `InMemoryEventLog`'s is); scoping a backend whose `close()` releases a real resource would break its own assembly read.

This is what lets a graph-producing dry-run trace entirely in memory (no NDJSON file, no DynamoDB round-trip). Both dry-run entrypoints rely on it: `dry_run_pipe_in_process` (`pipelex/pipe_run/dry_run_in_process.py` — the graph arm of protocol `validate` and of the single Temporal validation activity) and `dry_run_pipeline` (`pipelex/pipeline/dry_run_pipeline.py`) itself — these functions exist to produce a graph, so they install their own scoped `InMemoryEventLog` rather than depending on the host having tracing configured (a host with `runtime.tracing.is_enabled = false`, like pipelex-api's `/validate` in direct mode, still gets its graph). A run that nonetheless finishes without a graph raises the typed `DryRunGraphNotProducedError`.

### Trace Events

The tracer writes one event for each thing that happens in the run, in the order it happens (`pipelex/tracing/trace_events.py`). Every backend carries the events whole: the NDJSON and DynamoDB logs store each one as its JSON and read it back through the discriminated union `AnyTraceEvent`, and the in-memory and buffering logs hold the objects themselves. Every event carries these fields:

- `pipeline_run_id`, `workflow_id` and `writer_id`, which name the run, the execution that wrote it, never empty and `direct` in direct mode, and the process that wrote it;
- `attempt`, the attempt of that execution, counting from 1, and `lineage`, the attempts it was dispatched under (see [Executions and Their Attempts](#executions-and-their-attempts));
- `path`, the [invocation path](#invocation-paths) of the invocation the event is about, `null` for a binding step, which runs no pipe;
- `timestamp`, and `sequence`, which rises with each event one writer writes;
- `event_kind`, which tells the event's kind;
- `mode`, `live` or `dry`, the mode of the run that wrote it.

An event is frozen, since it records what happened, and it computes its chain key once, when it is built, and keeps it in a private attribute, since every read and every assembly of a run reads it for each of its events; its chain and its store key are derived again from its fields at each read, the store key from that kept chain key. A copy made with `model_copy(update=...)` computes its chain key again from its own fields, since an update can change the fields it is read from. An event whose `workflow_id` is empty is refused when it is read, like any event in a shape this version does not accept, with `EventLogSchemaMismatchError`.

Each event kind that the hosted progress contract, which defines the run progress the hosted API reports, maps to a progress event carries that progress event's fields: the contract's `execution` is `workflow_id`, its `at` is `timestamp`, and its `kind` is read off `event_kind`.

The run's `TraceContext` carries the mode as `run_mode`, so a usage event that an activity writes from the context alone states it too. `mode` is required: an event stored by a version that did not write it is refused with `EventLogSchemaMismatchError` rather than read as live, and running the pipeline again writes a log in the current shape. `run_mode` is required too, with no default, on `TraceContext`, on `GraphTracerManager.open_tracer` and on the tracer's `setup`, since a default would stamp a dry run's events as live: whoever opens a trace states the mode, and a workflow that opens a tracer of its own for part of a run passes the `run_mode` of the context it received.

The mode a trace states is the one the run's pipes run in, which is not always the one requested: a keyless boot (`needs_inference=False`) runs a requested live run dry. `pipeline_run_setup` therefore resolves the run's mode once, before it opens the tracer, through `resolve_effective_run_mode` (`pipelex/runtime_hub.py`), which first refuses `is_mock_usage` on a live request and then applies the keyless coercion. The tracer, the trace context, the OpenTelemetry context and the pipe job all take that one value, so a forced dry run states `dry` on every event and on its graph, and opens no OpenTelemetry trace, as no dry run does. The kernel tier holds to the same rule from the other side: its caller opens the trace, so `PipelexKernel.make` refuses, with `TraceContextRunModeError`, a trace context stating another mode than the one `resolve_effective_run_mode` gives the run (see [The Pipelex Kernel](pipelex-kernel.md)).

| `event_kind` | Written when | What it carries |
|---|---|---|
| `pipe_start` | A pipe starts | The node, its parent, the pipe's code, its `pipe_ref`, its domain-qualified reference (`null` for a binding step), its type, description and domain, its node kind and its inputs; a `PipeSequence` also states `step_count`, the number of steps its author wrote, and a `PipeParallel` states `branch_count`, the number of its branches, both `null` on every other pipe |
| `pipe_end_success` | A pipe ends with an output | The node, the pipe's `pipe_code`, `pipe_ref` and `pipe_type`, as its start states them, its end time, its output and its metrics |
| `pipe_end_error` | A pipe fails | The node, the pipe's code, reference and type, its end time, the error's problem in the caller view located at the pipe, and its stack trace when the data inclusion asks for it |
| `pipe_end_skipped` | A pipe is lifted because a plain input is absent | The node, the pipe's code, reference and type, its end time, the reason, and the empty list a plural output still writes |
| `edge` | The tracer draws an edge | Its source, target, kind, label and stuff digests |
| `controller_output` | A controller registers an output it produced | The node and the output |
| `batch_item` | A `PipeBatch` extracts an item from its input list | The list and item digests, the item index and the batch's node |
| `batch_aggregate` | A `PipeBatch` adds an item's result to its output list, or the items of the list that result is | The digests of the output list and of the result, `item_index`, the place of the result's item in the batched list, which is not a place in the output list once lists are joined, and the batch's node. An item that gave nothing records no such event. A `PipeCondition` or a `PipeSequence` records the same event, with the index `0` and its own node, when it makes a list of one item of the value it was given |
| `parallel_combine` | A `PipeParallel` combines its branch outputs | The combined digest, the branch digests and their producers |
| `condition_output_merge` | A dry-run `PipeCondition` merges its outcomes' outputs (see [A Dry-Run Condition's Output](#a-dry-run-conditions-output)) | The merge record |
| `condition_resolved` | A live `PipeCondition`'s choice is final, before anything runs under it | The condition's node, `rendered_value`, the value its expression rendered, and `selected_outcome`, the outcome-map key the value matched, or `null` when the default outcome was taken |
| `batch_fanned_out` | A `PipeBatch` knows how many items it runs, before any item starts | The batch's node, `item_count`, and the pipe each item runs: `branch_pipe_code`, its bare code, `branch_pipe_ref`, its domain-qualified reference, and `branch_pipe_type` |
| `execution_data` | A pipe records details of its execution | The node, and the entries merged into its `execution_data` |
| `usage_report` | An inference job reports what it used | The node it is attributed to and its usage |
| `file_converted` | A step has the PDF it reads in place of an Office file, once per document, before its model is called | The step's node and what the PDF is: see [Office Files Read as PDFs](#office-files-read-as-pdfs) |
| `audio_converted` | A step has a recording converted, for its model to read or into the format it delivers, before its model is called or the speech is delivered | The step's node and what the conversion is: see [Recordings Converted](#recordings-converted) |
| `stuff_data` | The DynamoDB backend leaves the `data` of io items out of an event too large for its row; the tracer never writes one | The `rank` of the record among those of its event, and `stuff_data`, the values it holds, by stuff digest. Its other fields, `sequence` included, are those of the event the values come from |

#### Office Files Read as PDFs

A step that reads an Office file as its PDF, because its models may not all read the file or because it draws page views (see [Office File Conversion](../features/office-file-conversion.md)), writes one `file_converted` event (`FileConvertedEvent`) per document, on its own node, as soon as it has the PDF and before its model is called. A step that fails after a conversion it paid for therefore still records it. Its fields, beside those every event carries:

| Field | What it holds |
|---|---|
| `node_id` | The node of the step that read the document |
| `input_name` | The document's input path or prompt variable, such as `report` or `annexes[2]`; `null` for a document no input names, such as one given inline in a prompt |
| `format_key` | The original's format, such as `docx` |
| `origin` | `kept` when the PDF was found already kept for the file, made for a preview or an earlier step or run, and `made` when this step converted it |
| `converter_name` | The backend that made the PDF, `gotenberg` or `soffice`; `null` for a kept PDF, whose metadata does not name it |
| `converter_version` | The `converter-version` the PDF is stamped with; `null` for a kept PDF held by a storage provider that keeps no metadata |
| `page_count` | The PDF's number of pages, which is what a model reading it bills on |
| `conversion_seconds` | How long the conversion took; `null` for a kept PDF |

The event is recorded only on a node the tracer started, as execution data is, and only into an event log: the graph builders read it and draw nothing for it, so it appears in neither the `GraphSpec` nor its renderings. A dry run converts nothing and writes none.

#### Recordings Converted

A step that reads a recording converted, because its transcription model cannot read the original, or that delivers speech converted into the format it asks for, because its speech model does not write it (see [Audio Conversion](../features/audio-conversion.md)), writes one `audio_converted` event (`AudioConvertedEvent`) on its own node as soon as it has the conversion. A step that fails after a conversion it paid for therefore still records it. A recording whose length was only measured writes none. Its fields, beside those every event carries:

| Field | What it holds |
|---|---|
| `node_id` | The node of the step |
| `input_name` | The recording's input, such as `memo`; `null` for speech, which no input names |
| `purpose` | `model_input` for a recording converted for the model to read, `speech_output` for speech converted into the format the step delivers |
| `source_format` | The original's format, such as `m4a`; `null` when it is unknown |
| `target_label` | What it was converted into, such as `ogg-1ch-16000hz-16k`: the format, the channels, the sample rate and, for a lossy format, the bitrate |
| `origin` | `kept` when the conversion was found already kept for the recording, and `made` when this step converted it |
| `converter_name` | The backend that converted it, such as `ffmpeg`; `null` for a kept conversion, whose metadata does not name it |
| `converter_version` | The `converter-version` the conversion is stamped with; `null` for a kept conversion held by a storage provider that keeps no metadata |
| `duration_seconds` | The length of the converted sound, in seconds |
| `conversion_seconds` | How long the conversion took; `null` for a kept conversion |

As for a file conversion, the event is recorded only on a node the tracer started, and the graph builders draw nothing for it. A dry run converts nothing and writes none.

#### Decisions at Decision Time

A controller records each decision the moment it is final, so a reader following the trace while the run goes on knows a condition's outcome and a batch's width before the work under them runs. A live `PipeCondition` writes `condition_resolved` once its choice is final: at once for an outcome mapped to `continue` or `fail`, which runs nothing, and, for an outcome that runs a pipe, once it has found that pipe's inputs in working memory. A chosen pipe whose inputs are missing fails the condition before it runs, so the trace records no outcome taken, neither the event nor the execution data. A `PipeBatch` writes `batch_fanned_out` before its first item starts. A dry run runs every outcome of a condition and chooses none, so it writes no `condition_resolved` and no `SELECTED_OUTCOME` edge; a dry batch still writes `batch_fanned_out` for the items it runs. Both are graph events about a node of the tracer's graph: a run that emits no graph events, in costs-only mode, writes neither, and a tracer records a decision only on a node it started itself, as it records execution data, so a decision looked up on a tracer that does not hold the controller's node is dropped rather than written for a node that tracer's graph lacks.

The controllers register their execution data at the same moments:

- A `PipeSequence` registers `step_count` as it starts. It records no step number as each step starts: the number of a step is in the path of the pipe the step runs, `<sequence path>/step_<n>`.
- A `PipeParallel` registers `branch_count`, `add_each_output` and `combined_output_concept` before any branch runs.
- A `PipeBatch` registers `item_count` and `branch_pipe_code` with its fan-out. The two spellings of `branch_pipe_code` differ: the execution data carries the blueprint's field as its author wrote it, which may be domain-qualified, such as `my_domain.summarize`, while the `batch_fanned_out` event's `branch_pipe_code` is always the bare code, `summarize`, with `branch_pipe_ref` the qualified reference, `my_domain.summarize`.
- A live `PipeCondition` registers `evaluated_expression` and `selected_outcome` with its resolution. Here `selected_outcome` is the outcome itself, the code of the pipe it runs or `continue` or `fail`, where the `condition_resolved` event names the outcome-map key.

Both graph builders derive the `SELECTED_OUTCOME` edge from two facts of the run, by the one rule in `pipelex/graph/selected_outcome.py`: a condition's `condition_resolved`, and the start of a pipe whose parent is that condition's node, which can only be the pipe of the outcome it chose. The in-process tracer applies the rule at teardown to the resolutions it recorded and the nodes it holds; the assembler applies it after reading every event, whichever tracer wrote them. The edge is never drawn when the chosen pipe starts, because in a distributed run that pipe can start in another workflow, under a tracer of its own that never saw the resolution, so the edge would be missing from one graph of the run and present in the other. An outcome mapped to `continue` or `fail` starts no pipe under the condition, so it has no edge, and a resolution whose condition node is not in the graph draws none either, since the edge would have no source. The tracer still writes the edge as an `edge` event at teardown, as it does every derived edge, and the assembler regenerates it rather than reading that event, so it is never doubled. Neither builder reads `batch_fanned_out`, because a batch's items are already its children. Both builders therefore build the same graph from the same events.

### TraceContext Propagation

TraceContext is a serializable context that flows through pipe execution:

```python
class TraceContext(BaseModel):
    graph_id: str  # Unique graph identifier
    parent_node_id: str | None  # Parent pipe's node ID
    node_sequence: int  # Counter for generating node IDs
    data_inclusion: DataInclusionConfig  # What data to capture
    run_mode: PipeRunMode  # Live or dry, stated on every trace event
    parent_path: str | None  # Invocation path of the pipe whose children run under this context
    child_segment: str | None  # Segment a controller gives the next pipe it runs
    chain: list[ExecutionAttempt]  # The lineage of the writing execution, then its own {execution, attempt}; required

    def copy_for_child(self, child_node_id: str, *, next_sequence: int, invocation_path: str | None) -> TraceContext:
        """Create context for nested pipe execution, under the child's own invocation path."""
        return TraceContext(
            graph_id=self.graph_id,
            parent_node_id=child_node_id,
            node_sequence=next_sequence,
            data_inclusion=self.data_inclusion,
            run_mode=self.run_mode,
            parent_path=invocation_path,
            child_segment=None,
            chain=list(self.chain),
        )
```

A controller names the place of each pipe it runs before it runs it: it hands the pipe `job_metadata.for_child_at(segment=..., run_mode=...)`, a copy whose trace context carries the segment, and the pipe's start derives its path from the context's `parent_path` and that segment (`TraceContext.invocation_path`). In a dry run the copy also adds the segment to `JobMetadata.dry_run_place`, traced or not, which seeds the pipe's mocks (see [One Seed per Mock](./dry-run-mock-generation.md#one-seed-per-mock)); a live run leaves that field empty. A pipe started under a parent path without a segment, or with a segment and no parent path, cannot be placed: `TraceContext.invocation_path` raises `InvocationPathError`, a fault of the runtime, never of the method. Tracing never fails a run, so the tracer catches it, traces the pipe with a `null` path, which leaves every pipe under it unplaceable too, and logs the fault as an error, `A pipe was traced without its invocation path`, with the pipe's `pipe_ref` and `node_id` in its fields. An inactive tracer and the no-op tracer record nothing and derive no path at all. The invariant that every invocation has a path is enforced by the test suite instead: an autouse fixture in `tests/conftest.py` fails any test during which a tracer logged that fault.

### Invocation Paths

The hosted progress contract names every invocation of a run by its path (`pipelex/system/invocation_path.py`): the run's entry pipe's `pipe_ref`, then one segment per controller level, such as `filings.review_filings/step_3/item_2/step_1`. A path holds no counter, no run-scoped id and no engine's name, so the same invocation has the same path in every run of the same method, live or dry, on every engine.

| Segment | Added by | Names |
|---|---|---|
| `step_<n>` | `PipeSequence` | The pipe its step `n` runs, numbered from 1 as the author wrote the steps, binding steps included. The binding written for a dotted `batch_over` is no step of the author's, takes no number and has no path |
| `branch_<n>` | `PipeParallel` | The pipe of its branch `n`, numbered from 1 in declaration order |
| `item_<n>` | `PipeBatch` | Its branch pipe, run for item `n` of the list: the item at index 0 is `item_1` |
| `outcome_<key>` | `PipeCondition` | The pipe of one outcome group: the outcomes that run one pipe, the default included, form one group, named by the first key of the outcome map that runs it, percent-encoded (`high risk` gives `outcome_high%20risk`). Outcomes are grouped by the pipe the library resolves each to, however they spell it, so a dependency's pipe written `alias->domain.code` by one outcome and `alias->code` by another is one group |
| `default` | `PipeCondition` | The pipe of its default outcome, when no key runs that pipe |

A step or a branch that batches runs as the `PipeBatch` the runtime makes for it, at the step's or the branch's segment, with its items under it. A live condition, which takes one group, and a dry one, which runs the pipe of every group once (`PipeCondition.outcome_group_pipes`), name each pipe by the same path.

A path is absolute whichever execution emits it. A batch item that runs as an execution of its own receives its item's place with its input: the item's `JobMetadata` carries the trace context whose `parent_path` is the batch's path and whose `child_segment` is `item_<n>`, so the execution's tracer, opened with `received_context`, stamps every path under the item's.

### Executions and Their Attempts

An execution is a part of a run that emits events and that its engine runs, and may run again, as a whole: the run's own workflow, and each batch item a distributed engine runs as a child workflow. In direct mode the whole run is one execution, `direct`. Each run of an execution is an attempt, numbered from 1.

`GraphTracerManager.open_tracer` takes the execution as `workflow_id`, which must be the id the engine keeps across attempts, the attempt as `attempt`, and, for an execution another one dispatched, the trace context it received as `received_context`. A received context naming a place hands the new execution the dispatcher's chain as its `lineage`; the run's own workflow receives a context naming no place, and its lineage is empty. Every event the tracer writes stamps `workflow_id`, `attempt` and `lineage`, and so does every usage event, which takes them from the chain of the trace context it is reported under: `ReportingManager.set_event_log` takes no workflow id.

`TraceContext.chain` is therefore required, with no default, as `run_mode` is: a context that defaulted to the direct mode's chain would write the usage of a durable workflow's second attempt under `direct@1`, a chain no attempt of that workflow has: no later attempt would supersede it, and the store keys would no longer tell the two attempts' usage apart. A tracer's `setup` states the chain on the context it returns; a host that builds a context of its own, as one driving the [kernel](pipelex-kernel.md) does, states it too, `make_direct_chain()` in a single process.

A higher attempt of an execution, dispatched under the same attempts, supersedes the earlier one and everything it dispatched, at any depth (`pipelex/system/execution_chain.py`, `current_chain_keys`). The assembler builds the graph from current events only, so a retried invocation appears once, at its path, and a lost attempt leaves no failed node behind; the graph's `created_at` is the timestamp of its earliest current event, so an attempt lost long before its retry does not date it either. A superseded attempt's inference was spent all the same, so its usage still counts in the run's total, as unattributed usage.

The event logs keep every attempt's events: their dedup key is the event's chain, its writer, its kind and its sequence (`TraceEvent.store_key`), since attempts of one execution number their events from the same start. The chain key reads `<execution>@<attempt>` for each entry of the chain, percent-encoded and joined by `/`. The DynamoDB log's sort key is `EVENT#<chain digest>#<writer_id>#<sequence>`, the chain digest being the SHA-256 hex digest of the chain key and the sequence zero-padded to ten digits: the chain key grows with the lineage and with the length of its workflow ids, while DynamoDB refuses a sort key over 1,024 bytes, so the digest keeps the key one length at any depth, and, being the same for the same chain, lets a replayed write overwrite its own row. The row's chain is read back from its payload, which holds the whole event. A row an earlier version wrote, whose event carries no `attempt`, `lineage` or `path`, is refused with `EventLogSchemaMismatchError` when it is read, as in every event log, rather than deduplicated against a current row; the schema is the backend's own, and no other writer's is promised to match it. Every event log returns a run's events by one rule, `deduplicate_and_order_events` (`pipelex/tracing/event_log_protocol.py`): one event per store key, ordered by chain, then sequence, then writer, whatever order its store holds them in, which for DynamoDB is the order of the digests. The deduplication drops the second write of an event that a replay wrote again, which a log that appends holds twice; the DynamoDB log's key already keeps one row per event.

The NDJSON log writes one file per attempt of each execution and per writer, `<pipeline_run_id>/wf_<workflow_id>__c_<chain digest>.ndjson`, with `__w_<writer_id>` before the extension for a writer other than `primary`, which a direct run's own events always are, since they are written under its execution key, the chain digest being the one the DynamoDB sort key carries. Two attempts of one workflow, or a workflow that a new attempt dispatched again under the same name while its predecessor still drains, may write at once through handles of their own; naming the file by the chain keeps them from appending to one file, where their partial lines could interleave and leave the whole run's log unreadable. The reader reads every `.ndjson` file of the run's directory.

### Producer/Consumer Paradigm

Data flow in the graph follows a producer/consumer model:

- **Producers**: Nodes that create or output data (stuff). When a pipe outputs a value, it becomes the producer of that data item.
- **Consumers**: Nodes that receive or use data as input. When a pipe takes a value as input, it becomes a consumer of that data item.

Each piece of data is identified by a **digest** (a unique hash). This allows the tracer to track where data originates and where it flows, even when the same value passes through multiple pipes.

```
Producer Node ──(outputs)──► Stuff (digest: abc123) ──(inputs)──► Consumer Node
```

This paradigm enables:

- Automatic DATA edge generation without explicit wiring
- Visualization of data lineage across the execution graph
- Debugging by tracing which pipe produced unexpected output

### A Dry-Run Condition's Output

A stuff usually has one producer. The exception is the output of a `PipeCondition` in a dry run, which runs every outcome because it cannot know which one a live run would take. Every outcome writes the condition's one slot, so the graph draws that slot as one stuff with a producer per outcome, which is also the shape the static graph builder in mthds-ui draws for the same method.

The condition runs every outcome but the last on a copy of the working memory and run params it received, as `PipeParallel` runs its branches, so no outcome reads what a sibling wrote. The last outcome is the default outcome's pipe when the default is a pipe, the others running before it in sorted order. It runs on the condition's own memory, so the steps after the condition read its stuff, which is the condition's output digest.

Once every outcome has run, the condition registers a `ConditionOutputMerge` (`pipelex/graph/condition_output_merge.py`) through the tracer's `register_condition_output_merge`, which the event log carries as a `ConditionOutputMergeEvent`. It names the condition's node, its output digest and the digests the other outcomes minted for the slot. Only a stuff minted inside the condition is merged: an outcome that hands back a stuff it was given keeps its digest, and nothing is merged when the last outcome resolves its slot absent. Both graph builders apply every merge to the finished graph through `apply_condition_output_merges`, which moves each merged digest onto the condition's, transitively for a condition run as another condition's outcome, across every io item and every edge's stuff digests. The last step of an outcome sequence and the output list of an outcome batch therefore move with their outcome.

Each outcome's io item keeps its own concept and multiplicity, so its node still says what that outcome writes. The graph's values follow the rename: the condition's output digest keeps the value it holds, the last outcome's, and a merged digest's value is kept under it only when it holds none. When the merged outcomes write different concepts or multiplicities, or declare different ones, the merge also carries the condition's declared output concept, a list when the declaration or the invocation's `nb_output` or `multiple_output` makes it one. The declarations count because an outcome's stuff can stand for several: an outcome that is itself a condition hands back only its last outcome's stuff, while its declaration covers every one of them. A list is recorded as `True`, never as an item count, as on every other io item. A condition run as a `PipeBatch`'s branch is given the branch's stuff code, which every outcome mints under, so there is no digest to merge; when its outcomes still write or declare different outputs, the condition records a merge with no merged digest and the typing alone.

The rewrite gives that typing to every io item on the shared stuff whose node is not inside the condition's outcomes, read off the finished graph's `CONTAINS` edges: the condition's own item, every controller whose output is the condition's, such as a sequence ending on the condition or a batch branch's sequence, and every step reading the stuff. A consumer typing a stuff from the first item naming its digest, which is an enclosing controller's, therefore reads the declaration rather than the concept of whichever outcome ran last. When several typed conditions are merged onto one stuff, an item takes the typing of the outermost one whose outcomes it is not inside, and a node inside another condition's outcomes takes a typing only when it is that typed condition or encloses it: an outer outcome sequence ending on an inner condition carries the inner typing, while the inner condition's sibling outcome keeps its own concept.

When the condition declares a list over an outcome giving one value, the value becomes the one item of a list the condition makes (`pipelex/pipe_controllers/one_item_list.py`), and it is that list, not the value, that the outcome leaves in the slot and that the merge moves. The value keeps its own digest and its own producer, the outcome's pipe, and a `BATCH_AGGREGATE` edge leads from it to the list, so what reads the list is drawn after the pipe that gave the value. A `PipeSequence` declaring a list over a last step giving one value records its list the same way, in a live run as in a dry one.

An outcome that is a `PipeParallel` or a `PipeBatch` writes the shared stuff as a controller, combining its branches or aggregating its items into it, so it is no producer of the stuff. `GraphAnalysis` still counts it as one of the stuff's writers, so the stuff belongs to the condition all the same. A condition that makes a list of one outcome's value while another outcome gives a list is itself one of the writers, and the stuff belongs to it too, whatever contains it.

### Data Flow Edge Generation

DATA edges are generated at teardown by correlating input/output digests:

```python
def _generate_data_edges(self) -> None:
    for consumer_node_id, node_data in self._nodes.items():
        for input_spec in node_data.input_specs:
            if input_spec.digest is None:
                continue
            producer_node_id = self._stuff_producer_map.get(input_spec.digest)
            if producer_node_id and producer_node_id != consumer_node_id:
                self.add_edge(
                    source_node_id=producer_node_id,
                    target_node_id=consumer_node_id,
                    edge_kind=EdgeKind.DATA,
                    label=input_spec.name,
                )
```

---

## GraphAnalysis

Pre-computed analysis layer that extracts common information for renderers:

```python
analysis = GraphAnalysis.from_graphspec(graph_spec)

# Lookups
node = analysis.nodes_by_id["node_123"]
children = analysis.get_children("controller_node")
is_root = analysis.is_root("node_123")

# Data flow
stuff_info = analysis.get_stuff_info(digest="abc123")
producers = analysis.get_producers(digest="abc123")
consumers = analysis.get_consumers(digest="abc123")
```

| Attribute | Purpose |
|-----------|---------|
| `nodes_by_id` | Fast node lookup by ID |
| `containment_tree` | Parent → children mapping |
| `child_node_ids` | All nodes that have parents |
| `controller_node_ids` | Nodes with children |
| `root_nodes` | Top-level nodes |
| `stuff_registry` | Digest → StuffInfo |
| `stuff_producers` | Digest → producer node IDs, more than one for a dry-run condition's output |
| `stuff_consumers` | Digest → consumer node IDs |
| `shared_stuff_controllers` | Digest → the deepest controller holding every writer, itself included, for a stuff with several writers: its producers, and the controllers combining or aggregating into it, a parallel, a batch, or a condition or a sequence making a list of one item. That controller's output item types the stuff in `stuff_registry` |

---

## Rendering

### Mermaidflow

Converts GraphSpec to Mermaid flowchart syntax with controller subgraphs:

```python
from pipelex.graph.mermaidflow.mermaidflow_factory import MermaidflowFactory

mermaidflow = MermaidflowFactory.make_from_graphspec(
    graph_spec,
    graph_config=graph_config,
    direction=FlowchartDirection.TOP_DOWN,
    include_subgraphs=True,
)

print(mermaidflow.mermaid_code)
```

**Output structure:**

- Controllers rendered as subgraphs
- Operators rendered as rectangles inside subgraphs
- Stuff nodes (data items) rendered as stadium shapes
- DATA edges connect producers → stuff → consumers
- A stuff with several writers is rendered once, inside the deepest controller holding them all, which may be one of them, never inside a parallel outcome combining into it, with an edge from each producer

In the standalone viewer (`mermaidflow.html`), clicking a stuff node opens its JSON content, and an image or PDF output also offers a preview rendered from the URL that JSON carries.

### ReactFlow HTML

ReactFlow HTML is generated directly from GraphSpec — no intermediate ViewSpec layer. The HTML generator embeds the page's data as JSON elements, and the viewer pinned in `standalone_assets.py`, loaded from jsDelivr, handles dataflow analysis, layout and rendering in the browser.

| Element | Content |
|---------|---------|
| `pipelex-graphspec` | The GraphSpec as `graphspec.json` holds it, `stuff_data` included |
| `mthds-pipe-io-artifacts` | What describes the data of the graph's pipes, an object holding `pipe_io_contracts`, `input_form` and `output_form`, each keyed by `pipe_ref`; left out when the writer holds none |
| `mthds-sources` | The method's `.mthds` files the graph was built from, a list of `{name, content}`; left out when the writer holds none |
| `pipelex-config` | The viewer's settings, from `ReactFlowRenderingConfig` |

A GraphSpec records what the method's pipes did, not all the method says. From the files, the viewer derives the method's **default readings**, such as the stage each step belongs to and the thread the method's subject follows, as the MTHDS standard defines them, and draws them in its simple style. The page opens in the detailed style, and the toolbar's style menu switches to the simple one. Without the files, the simple style draws the steps with no readings.

!!! warning "The page contains the method's source"
    The `mthds-sources` element holds the whole text of each file, prompts and comments included. Whoever receives the page can read the method, so share the page only with people you would give the method to. To share a graph without the files, render the saved graph again with `pipelex graph render graphspec.json`: that page still holds what the GraphSpec records, each pipe's definition, prompts included, and the run's data. To leave the definitions out as well, set `pipe_and_concept_registry = false` under `[interpreter.pipeline_execution.graph.data_inclusion]`: the GraphSpec then carries no registries and no page embeds the files, though the prompts a run rendered stay in its steps' execution data.

**Where the method's files come from.** The parser keeps the text it read on each bundle blueprint (`PipelexBundleBlueprint.mthds_text`), so the page holds exactly what was loaded for the run and no folder is read again. At the end of a run that has a graph, inside the run's library window, `collect_method_sources` (`pipelex/pipeline/method_sources.py`) gathers them and `PipeRun` sets them on the output as `pipe_output.method_sources`. `dry_run_pipeline` returns them beside the graph, with the artifacts that describe its data.

**Which files.** Only the files the run's entry pipe reaches: those declaring a pipe it runs, however deep, a concept one of those pipes reads or writes, or a concept one of those refines or holds in a field. Another method lying in the same library directory is never embedded, and neither are a dependency package's files. Each file is named by its path in the method's folder, never by a path of the host, and a name two files share is numbered.

**When there are no files.** The `mthds-sources` element is left out when the writer holds no source: `pipelex graph render`, which reads a saved graph alone, a run whose entry pipe belongs to a dependency package, and a page a worker delivers for a remote orchestrator, since the worker loads the method from a crate, which carries no text. `method_sources` is a private attribute of `PipeOutput`, so it is in no API response, no schema and no serialized output. When a remote orchestrator's output comes back to the process that started the run, that process holds the method and sets the files again.

Every `<` in an embedded element is written `\u003c`, so a prompt holding `</script>` cannot end the element.

**The recorded values.** A click on a data node shows the value the run recorded for it. The GraphSpec holds the value, and the viewer lays it out from the `mthds-pipe-io-artifacts` element, whose entries are those of the three companion files beside `graphspec.json` (see [Outputs](#outputs)). They are the artifacts of the run that recorded the graph, `pipe_output.pipe_io_artifacts`, cut down to the pipes the graph names: a run describes every pipe of its library, and another method lying beside this one stays out of a page that may be shared. A page a worker delivers for a hosted run embeds them, since they are declarations and not the method's source, and lie beside the delivered graph already. For the same reason no `data_inclusion` setting leaves them out, as none leaves out the companion files. `pipelex graph render` reads the three files from the graph file's own directory. Without all three, or when one cannot be read, which logs a warning, the page shows a data node's concept and structure alone. A dry run's page embeds them too, but the viewer shows no value there, since a dry run makes its values up.

---

## Configuration

### Event Log Backend

```toml
# pipelex.toml (default values)
[runtime.tracing]
is_enabled = true
backend = "ndjson"              # "ndjson" or "dynamodb"

[runtime.tracing.ndjson]
traces_dir = ".pipelex/traces"

[runtime.tracing.dynamodb]
table_name = ""                 # Required when backend = "dynamodb"
region = ""                     # Required when backend = "dynamodb"
retention_days = 30             # Each event's `ttl` is its write time plus this many days (at least 1)
```

See [Event-Log Transport and the Scoped Override](#event-log-transport-and-the-scoped-override) for what each backend does with these settings.

### GraphConfig

```toml
# pipelex.toml (default values)
[interpreter.pipeline_execution.graph]

[interpreter.pipeline_execution.graph.data_inclusion]
stuff_json_content = true       # Record each value's full serialized data, once, in GraphSpec.stuff_data
error_stack_traces = true       # Include stack traces, except in the graph of a completed run
pipe_and_concept_registry = true  # Include pipe and concept registries in the GraphSpec, and the method's files in the ReactFlow page

[interpreter.pipeline_execution.graph.graphs_inclusion]
graphspec_json = true           # Generate GraphSpec JSON, and its three companions beside it
mermaidflow_mmd = true          # Generate Mermaid code
mermaidflow_html = true         # Generate Mermaid HTML
reactflow_html = true           # Generate ReactFlow HTML
```

### MermaidRenderingConfig

| Option | Description |
|--------|-------------|
| `direction` | Flowchart direction (`top_down`, `left_to_right`) |
| `is_include_data_edges` | Show data flow edges |
| `is_include_contains_edges` | Show containment edges |
| `is_include_selected_outcome_edges` | Show condition-result (selected outcome) edges |
| `is_show_stuff_codes` | Show digest in stuff labels |
| `style.theme` | Mermaid theme (default, base, dark, forest, neutral) |

### ReactFlowRenderingConfig

| Option | Description |
|--------|-------------|
| `is_use_cdn` | Load the graph viewer assets from a CDN (jsDelivr) instead of inlining them |
| `layout_direction` | Flowchart layout direction (`top_down`, `left_to_right`), converted internally to Dagre's TB/LR |
| `nodesep` | Node separation in pixels |
| `ranksep` | Rank separation in pixels |
| `edge_type` | Edge style (bezier, smoothstep, step, straight) |
| `initial_zoom` | Initial viewport zoom |
| `pan_to_top` | Pan the viewport to the top on load |
| `default_title` | Title of the generated HTML page |
| `show_batch_controller` | Render controller pipes as grouping containers |
| `style.theme` | The theme the page opens in (light, dark, system) |
| `style.palette` | Node color palette (`yellow_blue`, `dracula`) |

---

## IOSpec Data Capture

IOSpec describes a stuff a node reads or writes:

```python
class IOSpec(BaseModel):
    name: str  # Variable name
    concept: str | None  # Concept code
    content_type: str | None  # MIME type
    preview: str | None  # Truncated preview (max 200 chars)
    size: int | None  # Content size
    digest: str | None  # Unique identifier for data flow
    data: IOData | None  # Full serialized content, on a trace event's item only
    multiplicity: bool | int | None  # True for a list, None for a single value
    extra: dict[str, Any]  # Extra markers, e.g. `optional` on a declared-optional (`?`) output, `data_omitted_bytes` on data left out for size
```

Every site that records a stuff on a node builds its IOSpec with `make_stuff_io_spec` (`pipelex/graph/stuff_io_spec.py`): a pipe's declared inputs at its start, its main output at its end, a lifted pipe's plural companion slots, and a `PipeParallel`'s branch outputs. `concept` is always the bare concept code, and `multiplicity` says whether the stuff is a list, in the encoding the pipe registry uses for a stuff spec: `true` for a variable-length list, a positive integer for a fixed count, `null` for a single value. A run reads it off the value it holds, so a list is `true` whatever its length, an empty list from a lifted plural output included, and a batch's item is single while its aggregate is a list. It never writes the item count, which would make a one-item list read as single and an empty one write `0`. Because the trace events carry the IOSpec whole, both graph builders show the same marker, and a stuff reads the same on its producer's io item and on its consumers'. The Mermaid renderer labels such a stuff `Record[]`.

With `stuff_json_content` on, the first node to record a stuff puts its full serialized content in the item's `data`, and the trace event of that node carries it. Every later item naming the stuff has its `digest` and no `data`, on the node and in the event, so a value is written out once however many steps read it, and the events of a run grow with the values it makes rather than with the times they are read. Both graph builders keep the value in the graph: `lift_io_data` (`pipelex/graph/graphspec.py`) moves the item's `data` into `stuff_data` under its digest, and the node keeps the item without it.

- **What counts as written** is what a node recorded. The tracer's `GraphValuesMeter` (`pipelex/graph/stuff_io_spec.py`) learns it from the tracer as it keeps the item, so a value prepared for a node that never started is written by the next one.
- **A list with gaps counts as written only once a copy with its gaps was.** A pipe reading a list as `X[]` is handed the items that exist, under the digest of the list with its gaps, so the first node to record a list may write it without them. The first node to record it with them then writes it again, and a pipe reading the list under two names writes it on the one that holds the gaps. The graph keeps the list with its gaps whichever copy was written last, a copy the event store wrote apart included.
- **Each tracer writes its own values.** A digest without a value was always written earlier by the same tracer, in an event of the same attempt. A new attempt, or a batch item that an orchestrator runs as a workflow of its own, has its own tracer and writes each value it records once, so its events are complete without those of another process, and an attempt left out of the graph takes no value away from the others.
- **A replay writes a value again after it ends.** An orchestrator that replays its workflow code, such as Temporal, records the run's first nodes again, in events its store keeps from the execution before, and a value that the workflow code made has another digest there. So what a tracer records while the code is replaying (`get_workflow_execution`, `pipelex/system/telemetry/workflow_execution.py`) counts as written only until the replay ends, and the first node to read the value after it writes it once more.
- **A reader of one event** that finds a digest and no `data` finds the value in the events before it, where they are in the order they were written. When the event that carried a value could not be written, the graph keeps every item naming it, without its value, as it does when values are left out.
- **The value kept for a digest is the last one written.** In a live run a stuff keeps one content, and it is recorded as the first node to record it saw it. A dry run writes a condition's one stuff from each of its outcomes in turn, so there an output is written again when its content is not the one last written, and the graph records the value the condition returns.

Events written by an earlier version carry the value on every item, and the graph is assembled from them in the same way.

Distinct stuffs may still hold one part, such as the outputs of several `PipeCompose` steps that each copy one input with `{ from = "x" }`, and the graph writes that part out again in each of their values. So the values a run's graph records are held together to the run's repetition limits, `max_repeated_values` and `max_repeated_characters` under `[interpreter.method_limits]` ([Library configuration](../configuration/config-technical/library-config.md)), as they are recorded. Each recording site passes the run tracer's `GraphValuesMeter` to `make_stuff_io_spec`, which admits the stuff's content to it before writing the content out: a stuff already recorded adds nothing, and a new one is measured with every value recorded before it, visiting only the parts none of them held. Past either limit the run fails with `pipelex.deployment.repeated_values_over_limit`, at the pipe whose value passed it, as a pipe whose own output repeats too much does. This covers the values a run drops before it ends, such as the intermediate values of each `PipeBatch` branch, which the check of the run's values at its end never sees. A branch works on deep copies of the values it reads, so each place that makes such a copy tells the meter which value it was made from (`note_memory_copy`, `note_snapshot`, `note_copies`): the items and memories of a `PipeBatch`, the memories of a `PipeParallel` and of a dry run's condition outcomes, a binding step, and the memory put back after a tolerated failure. A list or an object built from a copy then counts as repeated in every branch, as a text already did, and as it would in a plain sequence. A `PipeCompose` field of another type than the value it reads builds that value again, and the step tells the meter which value it was built from (`note_rebuilt`), so that a converted value counts as repeated as one copied as it is does. A plain list or mapping a path ends on, such as `table.numbers`, is built again even for a field of its own type, and so are the lists and mappings inside it that the field's type names a type for; a field that admits anything keeps it as it is. A list read as `X[]` while it has missing items is handed to the pipe as a shorter list, which the meter is told of too (`note_list_without_gaps`). Such a step also holds what it is about to build to the same limits before it builds it, whether or not the run keeps a graph. What the runtime itself writes out twice is not counted twice, since it repeats each value once at most rather than as often as a method copies it: a `PipeBatch` item, a copy of an item of the batched list, is admitted uncounted (`admit_copy`), and a `PipeBatch`'s list of its branches' results, or of the items of the lists they gave, or a `PipeParallel`'s combination of its branches' results counts each result it holds as already written (`admit_gathering`), so a wide batch is never refused for its width. With `stuff_json_content` off, the graph records no values and none is measured.

!!! warning "Preview Truncation"
    Previews are automatically truncated to 200 characters. Use `--graph-full-data` to record each value's complete content beside its preview. Stack traces are capped at 2000 characters whatever the data inclusion, keeping the innermost frames and exception line of their root cause and of the error that ended the pipe.

---

## Validation

GraphSpec validation enforces invariants:

```python
from pipelex.graph.validation import validate_graphspec

validate_graphspec(graph_spec)
```

| Invariant | Error |
|-----------|-------|
| Duplicate node IDs | `GraphSpecValidationError` |
| Duplicate edge IDs | `GraphSpecValidationError` |
| Edge references non-existent node | `GraphSpecValidationError` |
| Failed node without error spec | `GraphSpecValidationError` |

---

## Syntax Quick Reference

| Pattern | Purpose |
|---------|---------|
| `GraphSpec.to_json()` | Serialize to JSON string |
| `GraphAnalysis.from_graphspec(g)` | Pre-compute analysis |
| `MermaidflowFactory.make_from_graphspec(...)` | Generate Mermaid |
| `generate_reactflow_html(graphspec, config=...)` | Generate ReactFlow HTML |
| `generate_graph_outputs(g, graph_config=..., pipe_code=...)` | Generate all outputs |

---

## Files Reference

| File | Purpose |
|------|---------|
| `pipelex/graph/graphspec.py` | Canonical GraphSpec model |
| `pipelex/core/concepts/concept_meaning_facts.py` | The meaning facts a concept's registry entry carries: its hints, its unit and its fields' facts |
| `pipelex/tracing/trace_events.py` | The trace events and their discriminated union |
| `pipelex/tracing/graphspec_assembler.py` | Builds the GraphSpec from a run's trace events |
| `pipelex/tracing/usage_attribution.py` | Per-node usage accumulation and subtree rollup |
| `pipelex/graph/graph_tracer.py` | GraphTracer implementation |
| `pipelex/graph/graph_tracer_manager.py` | Singleton manager for tracers |
| `pipelex/graph/graph_tracer_protocol.py` | Protocol + NoOp implementation |
| `pipelex/system/trace_context.py` | Serializable tracing context — sits below `graph/` because it rides in every job's metadata |
| `pipelex/system/data_inclusion_config.py` | Data-capture flags carried by the trace context, surfaced in the TOML under `interpreter.pipeline_execution.graph.data_inclusion` |
| `pipelex/graph/graph_analysis.py` | Pre-computed graph analysis |
| `pipelex/graph/condition_output_merge.py` | The merge record of a dry-run condition and the rewrite both graph builders apply |
| `pipelex/graph/selected_outcome.py` | The rule both graph builders derive a live condition's `SELECTED_OUTCOME` edges by |
| `pipelex/graph/graph_factory.py` | Output generation factory |
| `pipelex/graph/graph_config.py` | Configuration models |
| `pipelex/graph/validation.py` | GraphSpec validation |
| `pipelex/graph/exceptions.py` | Graph-specific exceptions |
| `pipelex/graph/mermaidflow/` | Mermaid rendering |
| `pipelex/graph/reactflow/` | ReactFlow rendering |

---

## Next Steps

- [:material-sitemap: Architecture Overview](./architecture-overview.md){ .md-button .md-button--primary }
- [:material-image-multiple: Image Handling in LLM Prompts](./image-handling-in-llm-prompts.md){ .md-button }
