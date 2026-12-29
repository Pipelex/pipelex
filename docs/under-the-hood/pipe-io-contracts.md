# Per-Pipe IO Contracts

Every valid `validate` report carries a **`pipe_io_contracts`** map: for each pipe, the typed contract of what it takes in and what it produces. It sits beside the [input-form descriptor](input-form-descriptor.md) on the same report, and the two are keyed identically — by the namespaced `pipe_ref` (`domain.code`) — over exactly the same set of pipes, `PipeSignature` placeholders included.

Reach for `pipe_io_contracts` when you need the schema and the declared contract; reach for `input_form` when you are building a form and want field kinds, defaults, and choices without reading schemas.

## Where it lives

- `mthds.protocol.pipe_io_contracts` — **the wire models** (`PipeInputContract`, `PipeOutputContract`, `PipeIOContract`, `IOMultiplicity`, `PresenceMarker`), declared by the MTHDS standard's Python client and mirroring its `pipe-io-contracts` page. Pipelex does not declare a second copy of them.
- `pipelex/pipeline/pipe_io_contracts.py` — the one public derivation, `build_pipe_io_contracts(pipes)`, which imports and re-exports those models. Because it constructs the standard's own closed shapes, a projection that drifted from the standard fails at derivation rather than on the wire.
- `PipelexValidationReport.pipe_io_contracts` (`pipelex/pipeline/validation_report.py`) — where the artifact travels.
- `pipelex/pipeline/validate_in_process.py` — the in-process assembly derives it inside the validation library's window, right beside `build_input_form`. Iterating the same loaded pipes is what makes the two key sets equal by construction.

## What an entry carries

Each pipe gets an `inputs` map and one `output`.

An **input entry** carries the `concept_ref`, the JSON Schema of its content (`json_schema`), and two facts about the slot as declared:

- `presence` — the authored marker, verbatim: `plain`, `optional` (`?`, the caller may omit it and the pipe handles absence itself), or `force` (`!`, must be provided, and the author asserted so). `plain` and `force` are both required; the distinction is the assertion, which lint and graph surfaces read.
- `multiplicity` — `single`, `variable` (`Concept[]`, unbounded), or `fixed` (`Concept[N]`), with `item_count` carrying the exact N on the `fixed` arm and `null` otherwise. `Concept[1]` is `single`: no list framing.

A third fact is written only when it holds: `optional_items: true`, on a slot authored `Concept?[]`, says that [items of the list may be missing](../building-methods/pipes/understanding-optionality.md#lists-whose-items-may-be-missing). The slot's `presence` stays `plain`, since a list as a whole is never absent, and the `items` of its `json_schema` accept the element schema or an absence document, in that order. No other slot carries the member, not even as `false`. An output entry follows the same rule.

An **output entry** carries `concept_ref`, the same `multiplicity` / `item_count` pair, its own `presence`, and `optional`. An output's `presence` is `plain`, `optional` (`?`, the pipe may give nothing) or `tolerant` (`??`, the pipe may give nothing, and its own failure becomes an absence); `!` is refused on outputs. `optional` is `true` for the last two, for a reader that only asks whether the value may be missing. Its `json_schema` is the schema of the payload the pipe resolves to, the concept's content model, which departs from an input's on the plural arm: a `Concept[]` output resolves to a list content, an object holding its elements under `items`, never a bare array. On the single arm an output's schema and an input's are the same bytes, but for a `YesNo`, which the standard reads by position.

## A yes/no answer: the verdict alone on the input side

A caller supplies a `YesNo` as its verdict, and only a producer may report a probability beside it. An input's schema states a `YesNo` as an object with `yes_no` alone, required: the single slot, each item of a plural one, a concept that refines `YesNo`, and a structure's `YesNo` member at any depth. A form therefore finds one property to put its checkbox's value in, and a ticked box goes out as `{"yes_no": true}` in its envelope. An output's schema keeps `probability`, optional, beside the verdict, since that is what a run can produce. The runtime still accepts a probability sent inside the explicit `{concept, content}` envelope; the contract simply does not ask a caller for one.

## A value the runtime may store

`native.Text`, `native.Markdown`, `native.Html` and `native.JSON` may hold their value in the run's storage: past the inline threshold, the value travels as its reference, a `url` with its `size`, `mime_type` and `preview`, in place of the value field (`text`, `inner_html` or `json_obj`). A contract's schema for such a concept, or for a concept refining one, states both forms, every field optional, exactly as the standard pins the native, so it validates the payload a run produces in either form. A raw HTTP caller reads an output this way: a `main_stuff` whose content carries `text` holds its value, and one whose content carries `url` holds a reference to it, to be read from storage. The same shape reaches a nested value, such as a `Page`'s text.

```json
{ "text": "A short answer." }
{ "url": "pipelex-storage://…/generated/9f2c41…/value.txt", "size": 48213, "mime_type": "text/plain", "preview": "The first few hundred characters…" }
```

The rule that a value carries **exactly one** of its value field and `url`, and carries `size`, `mime_type` and `preview` only beside `url`, is a rule of values, which the runtime enforces when it builds a content. The schema does not state it with a `oneOf`: the standard's structure language has no cross-field form, so a schema carrying one would describe more than the pinned native says, and every consumer that renders or derives from these schemas would have to read a combinator for three natives alone. The [input-form descriptor](input-form-descriptor.md) states the inline form only, since a caller supplies the value itself, and a schema a model generates from asks for the value alone.

## Where the concept identity sits on the schema

The JSON Schema on an input names its concept: `title` is the `concept_ref`, `description` the concept's authored description. On a `single` slot those sit at the top level; on `variable` and `fixed` slots the schema is an array wrap that keeps them on `items`, and a fixed count adds `minItems`/`maxItems` on the wrap itself. A variable list carries no bounds.

```json
{
  "type": "array",
  "items": { "type": "object", "title": "my_domain.Gadget", "description": "…", "properties": { "…": "…" } },
  "minItems": 2,
  "maxItems": 2
}
```

## The one concept with no structure class: `native.Anything`

`native.Anything` is the only concept that declares no structure class, so its input schema cannot come from a pydantic render. (That is a different question from the three natives which declare no *pinned structure* — `Dynamic`, `Anything`, `Composite` — and therefore render as `unknown` in the [input-form descriptor](input-form-descriptor.md).) It publishes the identity annotations every rendered input schema carries and one constraint — `{"title": "native.Anything", "description": "…", "not": {"type": ["array", "null"]}}`. An `Anything` value is any JSON value but an array or null: a list is the multiplicity's to express, as `Anything[]`, and null is never an input. Multiplicity wraps exactly as above: `Anything[]` is an array of that schema, so every item carries the same exclusion, and a fixed count adds the bounds.

The schema and the input shaper agree on what a value may be: a string, a number, a boolean or an object at an `Anything` slot is shaped into its natural content (text, number, yes/no, JSON object) under the `native.Anything` concept, and an array or null at a single slot is refused, as the schema says. The two differ in two places the schema does not state: it wraps a single bare value sent to an `Anything[]` input into a one-item list, and it refuses an `Anything[]` item keyed exactly `concept` and `content`, which reads as an envelope.

## Which surfaces carry it

The protocol `validate` operation carries `pipe_io_contracts` on its report. The [Agent CLI](../tools/cli/agent-cli.md#validate) does not: `pipelex-agent validate` emits the verdict, `pending_signatures`, `is_runnable`, and its own advisory `warnings` array, and stops there — the typed contracts are not part of its envelope.

## Seeing it

`pipelex-dev trace-input-semantics` captures the contracts as `hop5_pipe_io_contracts.json` beside `hop5_input_form.json`, so an authored fact can be checked on both projections at once — see [Tracing Input Semantics](../contribute/trace-input-semantics.md). The emitted shapes are pinned by `tests/integration/pipelex/pipeline/test_pipe_io_contracts.py`.

## Related Documentation

- [Input-Form Descriptor](input-form-descriptor.md) — the renderer-facing view of the same inputs
- [Understanding Optionality](../building-methods/pipes/understanding-optionality.md) — the markers behind `presence`
- [Understanding Multiplicity](../building-methods/pipes/understanding-multiplicity.md) — the bracket notation behind `multiplicity`
