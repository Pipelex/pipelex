---
description: "Working memory enables data flow between pipes during pipeline execution. Learn how Pipelex stores and passes typed data across steps."
---

# Working Memory

!!! tip "MTHDS Standard Reference"
    Working memory is part of the MTHDS open standard. For the authoritative language specification, see [Working Memory](https://mthds.ai/latest/language/working-memory/) on mthds.ai. This page documents Pipelex-specific behavior and usage.

The **Working Memory** is the mechanism that enables data flow between pipes in your pipeline. It acts as a **temporary** storage space that exists for the duration of a single pipeline run.

## How Data Flows Between Pipes

When you compose pipes together with [PipeControllers](./pipe-controllers/index.md), you need a way to pass data from one pipe to another. This is where the Working Memory comes in.

Consider our marketing pipeline example from the [Designing Pipelines](index.md) guide:

```toml
[pipe.description_to_tagline]
type = "PipeSequence"
description = "From product description to tagline"
inputs = { description = "ProductDescription" }
output = "Tagline"
steps = [
    { pipe = "generate_tagline", result = "tagline" },
    { pipe = "extract_keywords_from_tagline", result = "keywords" },
]
```

How does data get from `generate_tagline` to `extract_keywords_from_tagline`? This is handled by the Working Memory:

1.  When a pipe in a sequence executes, its output is given a name using the `result` key (e.g., `result = "tagline"`).
2.  This named result is placed into the Working Memory as a `Stuff`.
3.  Subsequent pipes can then reference this data by its name in their `inputs` field (e.g., `inputs = { tagline = "Tagline" }`).

This mechanism allows you to chain pipes together, creating a flow of information through your pipeline.

Because a later pipe reads a stored value through an input, every name a value is stored under is a plain input name, like `tagline`: a `result`, a `batch_as` or a `PipeBatch`'s `input_item_name` written in any other form, such as `Tagline` or `marketing.tagline`, is refused with `invalid_input_name` (see [Stored names](pipe-controllers/PipeSequence.md#stored-names)).

## Working Memory Lifecycle

*   **Creation**: The Working Memory is created at the start of a pipeline run.
*   **Population**: Initial inputs are placed in the Working Memory before the first pipe executes.
*   **Updates**: As each pipe completes, its output (named via the `result` field) is added to the Working Memory.
*   **Access**: Any pipe can access data from the Working Memory by declaring it in their `inputs` field.
*   **Disposal**: The Working Memory is cleared when the pipeline run completes.

## In memory and on the wire

A stuff has two shapes, and which one you are looking at depends on which side of the runtime you stand.

*   **In memory**, a `Stuff` holds a resolved `Concept`: the runtime's own concept model, carrying the definition it needs to work — the description, the `structure_class_name` that names the content class, and what the concept `refines`. That definition is the library's: it comes from the bundle the method loaded.
*   **On the wire**, a stuff *names* its concept and carries no definition. Every dump of a working memory — the `working_memory.json` a run saves, the agent CLI's `--with-memory` envelope, the runner's response — spells each stuff as `{"stuff_code": …, "stuff_name": …, "concept": "<domain>.<Code>", "content": …}`, which is the form the MTHDS [CLI I/O contract](https://mthds.ai/latest/spec/cli-io-contract/) requires.

A stuff therefore cannot be rebuilt from its own dump alone: whoever reads it needs a library that holds its concept's definition.

**A saved `working_memory.json` is a record, not something to load again.** It shows what the run held, so that you or a tool can inspect it. Pipelex has no command that reads it back into a working memory, and its contents are not all written in a form that could be: a run on your machine writes a list as `{"items": […]}`, which the runtime does not read back as a list.

**The agent CLI's `--with-memory` envelope can be piped into another `run`, within limits.** Each of its stuffs becomes an input of the next run, its ref resolved through the library the receiving method loads, exactly as an input envelope's `"concept": "my_domain.Invoice"` is resolved (see [Providing Inputs](provide-inputs.md#the-explicit-format-escape-hatch)). It works under these conditions:

*   **The first run is called with `--with-memory --format json`.** The default Markdown output does not carry the working memory, and a run refuses it on stdin.
*   **The receiving pipe declares every stuff of the envelope as an input, under the same name.** The envelope holds the whole working memory, the first run's own inputs included, and the main output arrives under the name the method gave it, or under `main_stuff` when it gave none. A name the pipe does not declare is refused.
*   **The receiving method declares the same `<domain>.<Code>`.** The ref travels with its domain intact, so a method declaring `beta.Invoice` will not accept a stuff named `alpha.Invoice`, even where the two are shaped identically. That is deliberate: binding one domain's definition to another domain's data is the silent mistake the ref form exists to prevent.
*   **No stuff is a list, when the first run executed on your machine.** Its envelope writes a list as `{"items": […]}`, where an input takes a plain JSON list, and the next run reads that object as one single value. A list of texts is refused, and so is a list of a concept with a required field. **A concept whose fields are all optional accepts it as one empty value, and the items are lost without an error.** A run on the hosted Pipelex API answers a list as a plain JSON list, which the next run accepts.

When one of these does not hold, build the next run's inputs from the values you need instead, giving a list as a plain JSON list.

### The limit of `<domain>.<Code>`, and what this runtime does about it

The MTHDS standard defines two spellings for a concept on the wire: `<domain>.<Code>` for a concept the running method's own bundles declare (and for the native set), and `<package_address>::<domain>.<Code>` for a concept a **dependency package** contributes. **This runtime emits only the first, and resolves only the first** — it neither writes nor accepts the `::` form.

That is enough in the ordinary case, because the library a reader resolves against knows which package contributed each concept: a dependency's concept is held under its package address internally, so a bare `<domain>.<Code>` arriving from the wire finds it. What the bare form cannot express is a *collision* — when the running method's own bundle and one of its dependencies both declare, say, `scoring.WeightedScore`, the ref names both and nothing on the wire says which was meant. Rather than pick one and bind the wrong definition to your data, the runtime refuses the hydration and names every candidate it found. Two ways out: rename one of the two concepts, or keep them in methods that do not run together.

## Best Practices

*   **Meaningful Names**: Use descriptive names for your `result` values to make your pipeline easier to understand.
*   **Clear Contracts**: Each pipe's `inputs` field clearly declares what data it needs from the Working Memory.
*   **Fail Fast**: If a required input is missing from the Working Memory, the pipeline will fail immediately with a clear error message before the pipe executes.

For more information on how to execute pipelines and provide initial inputs to the Working Memory, see [Executing Pipelines](executing-pipelines.md).

