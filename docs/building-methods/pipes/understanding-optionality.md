---
description: "Optionality lets a Pipelex method declare that a value may legitimately be absent — with `?`, `??` and `!` presence markers, recorded absences, and static validation that proves every absence is handled."
---

# Understanding Optionality

Real methods meet values that may legitimately not exist: a nickname that was never provided, a document section that wasn't found, a branch of a condition that decided to produce nothing. Optionality makes that a first-class, declared part of your method's contract — instead of a crash, a fabricated placeholder, or a silent `null`.

This guide explains the presence markers (`?`, `??` and `!`), what happens at run time when a value is absent or a pipe fails, and the static validation that proves your method handles every possible absence before it ever runs.

## The Presence Markers

A concept reference in a pipe's `inputs` or `output` can carry a presence marker:

| Declaration | Meaning |
|---|---|
| `notes = "Note"` | **Plain** (default): the pipe needs the value. If it is absent, the pipe is skipped (see [lifting](#the-runtime-trichotomy-skip-run-or-fail)). |
| `notes = "Note?"` | **Optional** (`?`): the pipe runs even when the value is absent and handles absence itself. On an output, the pipe may resolve it as a *recorded absence* instead of a value. |
| `notes = "Note!"` | **Force** (`!`, inputs only): the pipe asserts the value must be present — an absent value fails the run loudly with `OptionalValueAbsentError`, carrying the full provenance of where absence came from. |
| `notes = "Note?[]"` | **A list whose items may be missing**: each missing item keeps its place, with the reason why. See [Lists whose items may be missing](#lists-whose-items-may-be-missing). |
| `output = "Note??"` | **Tolerant** (`??`, outputs only): everything `?` says, and the pipe's own failure becomes a recorded absence too, so the run goes on. See [Tolerating a failure](#tolerating-a-failure). |

Two grammar rules keep the model coherent:

- **A list as a whole is never absent.** `Note[]?` is invalid (`optional_marker_invalid`): when nothing is found, the value is the **empty list**. The one marker a list takes goes before its brackets, `Note?[]`, and speaks of its items. A fixed count takes none, and `Note??[]` is refused too: write `??` on the pipe that gives one value, and `?[]` on the list.
- **Each side has its own markers.** `!` is written on inputs only, since a pipe cannot assert its own output into existence, and `??` on outputs only, since it speaks of the pipe that gives the value: an input reading such a value is declared `?`. Both misplacements are refused as `optional_marker_invalid`, and the message names the marker to write instead.

Concept definitions, `refines`, and structure-field references never carry markers — presence is a property of a pipe's contract, not of a concept.

Markers work the same way in the [expanded slot form](index.md#understanding-the-pipe-contract): the `concept` key takes the identical grammar, so `notes = { concept = "Note?", hints = { intent = "prose" } }` is an optional input carrying a hint.

## The Runtime Trichotomy: Skip, Run, or Fail

At run time, a value slot resolves to a value **or a recorded absence** — never a silent hole. When a pipe is about to run and one of its inputs is absent, the marker decides what happens:

1. **Plain input absent → the pipe is skipped (lifted).** The pipe never runs; a `skipped` absence is recorded for its output, chaining to the upstream absence that caused the skip. Downstream pipes then see that output as absent and the same rule applies — absence propagates until something handles it.
2. **Optional (`?`) input absent → the pipe runs.** The pipe declared it can handle the absence — for template-rendering pipes that means guarding the reference (see [Guarding templates](#guarding-templates-over-optional-inputs)), and a construct's `from` field then holds nothing or takes its default (see [Reading an optional input in a construct](#reading-an-optional-input-in-a-construct)).
3. **Force (`!`) input absent → the run fails loudly.** `OptionalValueAbsentError` names the variable, the pipe, and the provenance chain back to where absence entered the flow.

A skipped pipe with a **plural** output resolves it as a real empty list (per the plural rule above), with a ledger note for observability — so downstream list consumers keep working.

### Absence records and provenance

Absence is carried as data: an `AbsenceRecord` with the variable name, a `kind` (`declared_absent` — a `?` output resolved absent; `skipped` — the producer was lifted; `not_provided` — the caller omitted an optional method input; `failed` — the producer failed and its `??` output tolerated it; `not_attempted` — a batch stopped before starting this item), a human-readable reason, the producing pipe, the upstream record it chains to when it was skipped, and the failure's problem when it failed. Provenance is captured when absence is produced, not reconstructed at failure time — so a `!` failure or a run report can always tell you *why* a value is missing.

The invariant everywhere: **a pipe run always resolves its declared output — a value, or a recorded absence.** An absent main output is a successful run; the CLI and the API deliver an explicit absence document, never an empty result. The [MTHDS standard](https://mthds.ai/latest/spec/cli-io-contract/) defines that document: `_absent` is `true`, a key no concept can declare as a field, and a member with no value is left out.

```json
{
  "_absent": true,
  "variable_name": "report",
  "kind": "skipped",
  "reason": "skipped because input 'illustration' is absent",
  "producing_pipe": "lay_out",
  "upstream": {
    "variable_name": "illustration",
    "kind": "failed",
    "reason": "The model refused to produce this content.",
    "producing_pipe": "draw",
    "problem": { "code": "model.content_refused", "…": "…" }
  }
}
```

To tell a person why a value is missing, follow `upstream` to the end and show that record's `reason`.

## Tolerating a Failure

By default, a pipe that fails ends the run. Declare its output `??` when the method is still worth finishing without that value:

```toml
[pipe.draw]
type        = "PipeImgGen"
description = "Draw an illustration of the topic"
inputs      = { topic = "Topic" }
output      = "Image??"
prompt      = "An illustration of $topic"

[pipe.lay_out]
type        = "PipeCompose"
description = "Lay out the page, with its illustration when there is one"
inputs      = { article = "Article", illustration = "Image?" }
output      = "Html"
template    = "<h1>$article.title</h1>{% if illustration %}@illustration{% endif %}"
```

When the provider refuses the image, or is down, `illustration` is absent and `lay_out` runs without it. For validation, `??` says the same as `?`: the value may be absent, so every reader must handle it.

**What is tolerated** is decided on the failure's [error code](../../errors/index.md), whose page says whether `??` tolerates it: a failure about what this run was given or produced, such as a prompt too large for the model, and a provider or another service that did not serve, a refused credential included. These always end the run:

- a mistake in the method, such as an unresolved reference;
- a refusal made for security, a cancellation and the run's time limit, whatever error wraps them;
- a configuration fault or a defect of the runtime;
- a refusal of the request itself, before any pipe starts, such as a missing input of the main pipe.

**When it applies.** The failure is judged once the retries of the call are spent. The nearest `??` pipe tolerates it: a PipeSequence declared `Text??` tolerates the failure of any of its steps, and working memory is put back as it was before the pipe ran, so no half-finished work reaches the rest of the run. When several branches of a parallel or items of a batch fail, `??` tolerates them only if it tolerates each of their failures. Every other name the controller always stores is then absent, or an empty list for a list. A step that asks the pipe for several items, with `nb_output = 3` or `multiple_output = true`, gets no tolerance, since a list cannot be absent.

**What remains visible.** The run is completed, the graph shows the pipe that failed as failed, with its problem, and the runtime logs the warning `A pipe failed and its output tolerates the failure` with the pipe, the error code and the class of the exception the failure started from. A dry run tolerates nothing: a failure there is a fault of the method.

**In a batch,** write `??` on the batched pipe and declare the list `X?[]`: the items that fail keep their place, and the others are made. See [Going on when an item fails](pipe-controllers/PipeBatch.md#going-on-when-an-item-fails).

## Lists whose items may be missing

A list declared `X?[]` may hold a **gap** in the place of an item. A gap is the absence record of that item, so it says why the item is missing: its pipe failed, a condition skipped it, the batch stopped before it, or the caller left it out.

A batch makes such lists ([When an item gives nothing](pipe-controllers/PipeBatch.md#when-an-item-gives-nothing)). What another pipe gets of the gaps follows from what it declares:

| The list | What happens to its gaps |
|---|---|
| enters a pipe through an input declared `X[]` | The pipe gets the items that exist, and an empty list when there is none. The list kept in working memory is unchanged, so a later pipe still sees the gaps. |
| enters a pipe through an input declared `X?[]` | The pipe gets every slot. |
| is read by a path that goes on past it, such as `{ from = "visuals.caption" }` in a sequence | The path reads the items that exist. No gap is kept, not even one due to a failure. When a missing entry matters, read the list itself, whose gaps stay in place, or declare the input of the pipe that follows `X?[]`. |
| leaves a pipe declared `X[]`, or feeds a field of a parallel's structure | The gaps are left out, unless one of them is due to a failure: the pipe then fails with the first such failure. |
| leaves a pipe declared `X?[]`, or is a component of a `Composite` | The gaps stay. |

So a pipe in the middle of a flow reads `X[]` freely, whatever became of the items, while a list whose gap is due to a failure never leaves a pipe as `X[]` with that gap silently removed. Two lists no longer have the gap to check: the one a path past a list reads, as above, and the one joined by a [batch over a pipe that gives a list](pipe-controllers/PipeBatch.md#when-the-branch-pipe-gives-a-list_1), where a skipped run adds nothing. To accept that a failed item is missing from the result, keep `X?[]` up to the main output, or put a pipe that reads `X[]` last.

**Where you may write `X?[]`.** As an output, on a `PipeSequence`, a `PipeBatch`, a `PipeCondition` or a signature. As an input, on every pipe but `PipeExtract`, `PipeTranscribe`, `PipeStructure` and `PipeDocGen`, which read the items that exist: declare `X[]` there. Anywhere else it is refused with `optional_marker_invalid`, whose message says what to declare instead.

**What validation asks for.** A list may hold failed items when it comes from a batch over a pipe declared `??`, from a batch over such a list whose pipe reads its item through a plain input, or from a pipe or an input declared `X?[]`. The sequence, the batch or the condition giving it must then declare `X?[]`, and it cannot feed a field of a parallel's structure (`optional_not_handled`). A list whose items can only be skipped asks for nothing.

**In the result,** a gap is written as an absence document in the slot of the item, and its position in the array is the position of the item:

```json
[
  { "url": "pipelex-storage://…", "caption": "The harbour at dawn" },
  {
    "_absent": true,
    "variable_name": "visuals",
    "kind": "failed",
    "reason": "The model refused to produce this content.",
    "producing_pipe": "draw_section",
    "problem": { "code": "model.content_refused", "…": "…" }
  }
]
```

**From a caller.** For an input declared `X?[]`, a caller may send such a document in the place of an item it does not have, one received from an earlier run included. The run records that the item was `not_provided`, and keeps the reason alone. Any other list refuses one with `input.invalid`.

**From Python,** `get_stuff_as_list` and `main_stuff_as_list` refuse a list that has gaps. `get_stuff_as_list_with_gaps` and `main_stuff_as_list_with_gaps` read it: each slot is an item, or a `GapContent`, which is false in a test and holds its `reason`.

## Optional Method Inputs

A `?` on your method's entry-pipe input makes it omittable by the caller: leaving it out of `inputs.json` (or the execute request) records a `not_provided` absence instead of raising the missing-input error. Plain and `!` inputs stay required at the boundary.

```toml
[pipe.brief_flow]
type        = "PipeSequence"
description = "Write a brief; enrich it when a hint is provided"
inputs      = { topic = "Topic", hint = "Hint?" }
output      = "Brief"
steps = [
  { pipe = "enrich_hint", result = "enriched" },
  { pipe = "write_brief", result = "brief" },
]
```

Here a caller may provide only `topic`. The `enrich_hint` step (which consumes `hint` plainly) is skipped, and `write_brief` — which takes the enrichment as `Enriched?` — runs with it absent.

## Guarding Templates Over Optional Inputs

A template that renders an optional input must guard the reference — otherwise validation rejects it, as the error type `optional_input_unguarded` under the code `method.optional_unhandled`, its `site` being `template`. Three guard idioms are recognized:

- **The optional block sigil `@?`** — inserts the input's content when present, renders nothing when absent:

```toml
prompt = """
Write a brief about this topic: $topic

@?enriched
"""
```

- **A presence block** — `{% if enriched %} ... {% endif %}` (any reference inside the block is guarded, including `$enriched` and attribute access).
- **An inline presence conditional** — `{{ enriched.text if enriched else "no enrichment" }}`.

The guard-lint covers every pipe that renders authored templates over its inputs: PipeLLM (prompt and system prompt), PipeCompose (its template, or every template field of its construct, nested ones included), PipeCondition (expression), PipeSearch, PipeJudge (prompt and question), PipeImgGen, PipeSpeechGen (text), and PipeDocGen (HTML template and filename). A PipeJudge's model sees an input only as its templates render it, so an optional piece of evidence is written `@?note` in its prompt, and renders nothing when it is absent. An optional image or document guarded this way in a PipeLLM, PipeImgGen or PipeJudge prompt is not handed to the model when it is absent, and the files that are present keep consecutive numbers.

## Reading a List Whose Items May Be Missing

An input declared `X?[]` is never absent, so the list itself needs no guard. Inserted whole, with `$visuals` or `@visuals`, it prints each item as usual and the reason of each missing one in its place:

```toml
[pipe.write_article]
type        = "PipeLLM"
description = "Lay out the article around the visuals that could be made"
inputs      = { article = "Article", visuals = "Visual?[]" }
output      = "Text"
prompt      = """
Lay out this article: $article

@visuals

Where a visual is missing, leave room for it and say why it is not there.
"""
```

A list of images or documents prints the number of each file it sends, such as `[Image 2]`, and the reason of a missing one between them. The files that exist keep consecutive numbers.

An item of the list may be a gap, which is false in a condition and has no field. So a template that reads a field of an item must first make sure that the item exists:

- **A condition on the item**, in a block or inline: `{% for visual in visuals %}{% if visual %}{{ visual.caption }}{% else %}Missing: {{ visual }}{% endif %}{% endfor %}`. Printing a gap prints its reason. The missing case may come first, as in `{% if not visual %}Missing: {{ visual }}{% else %}{{ visual.caption }}{% endif %}`.
- **A loop over the items that exist**: `{% for visual in visuals if visual %}{{ visual.caption }}{% endfor %}`.
- **The filter `select`**, which keeps them: `{{ visuals | select | map(attribute="caption") | join(", ") }}`, or `{{ visuals | select | list | length }}` to count them. `{{ visuals | length }}` counts every slot.

Validation refuses any other read of a field of an item, as `optional_input_unguarded` at the site `template`, in the templates listed above, the expression of a `PipeCondition` and an `output_filename` included. A read that validation cannot see, because the template builds it from a value of the run, fails the run rather than printing an empty text.

A construct cannot copy such a list, or anything in it, into a field, since a field holds no gap: `{ from = "visuals" }` is refused whatever the field, as `optional_input_required_field` at the site `construct_field`. Declare the input `Visual[]` to copy the items that exist, or write a text field with a template.

A function called by a `PipeFunc` tests each slot: see [Reading a list whose items may be missing](pipe-operators/PipeFunc.md#reading-a-list-whose-items-may-be-missing).

## Reading an Optional Input in a Construct

A PipeCompose in construct mode handles absence field by field. A field copying an optional input, `{ from = "note" }` or `{ from = "sender.name" }`, gets nothing when that input is absent: an optional field holds nothing, and a field with a `default_value` takes its default. This is how a method's last step assembles results some of which a PipeCondition may have left absent. A required field cannot do without its value, and `list_to_dict_keyed_by` needs a list to convert, so validation refuses either one fed from an optional input (`optional_input_required_field`). Make the field optional (`required = false`), with or without a `default_value`, write a text field with a guarded template, or feed it from a plain input, whose absence skips the pipe; under `list_to_dict_keyed_by`, only the plain input works. See [PipeCompose](pipe-operators/PipeCompose.md#construct-field-methods).

## Controllers Under Absence

Each controller has a defined behavior when a value inside its flow resolves absent:

- **PipeSequence** — steps consuming an absent value plainly are lifted (skipped), and the absence propagates step to step. The sequence's own declared output must account for it: if the last producing step can be lifted, the sequence output must be declared `?` (otherwise `optional_not_handled`). A list output cannot carry `?`, and one value that may be absent does not become [a list of one item](understanding-multiplicity.md#one-value-where-a-list-is-declared), so a sequence declaring a list over such a step is refused with `inadequate_output_multiplicity`. A step asking one value, with `nb_output = 1` or `multiple_output = false`, of a condition or a sequence that declares a list, or of a condition that declares one `Anything` over an outcome giving a list, may be absent too, without being lifted itself: the pipe giving the value inside it gives nothing when it is skipped, where it would have given an empty list without the request. Validation follows the sequence's maybe-absent values into the called pipe to find it, and an input the called pipe declares optional but the sequence always gives counts as present for what that pipe's own steps and outcomes read. It does not count as present for a name that a nested controller stores besides its result, such as the result of a nested sequence's own step: that name is maybe-absent whenever an optional (`?`) input of the nested controller can leave it so, whatever its caller gives. Asking one value of a pipe that reads such a name plainly is therefore refused even when the value would always be there, whether the name is stored inside the called pipe or by an earlier step of the sequence itself. Declare the input required in the nested controller that stores the name, and in every controller nested between it and the one reading the name. Dropping the request also works for a sequence declaring a list, but not for one declaring a single value, since the step then gives a list. A name a nested sequence, a condition's outcome or an `add_each_output` parallel stores in the sequence's memory carries its absence the same way, and a nested controller that is lifted records an absence for every name it always stores (an empty list for a list), so a later step reading one is lifted in turn. When its result is stored under one of those names, the name holds the result. A step that may be lifted may also run, so a name it stores on some runs only may hold either what it held before or the absence a run leaves there.
- **PipeCondition** — the `continue` outcome resolves the declared output as a **declared-absent** record (memory otherwise unchanged). A condition that can reach `continue` must declare its output `?` or `??` (`optional_output_required`). An outcome that takes plainly an input the condition declares `?` is lifted when it is chosen with that input absent: the condition's output then resolves absent, so the condition must declare it `?` (`optional_not_handled`), and every name the outcome always stores in the caller's memory may hold an absence too. A condition declaring a list refuses such an outcome with `inadequate_output_multiplicity` when the outcome gives one value, since an absence is not an empty list. An outcome giving a list is accepted, its lift giving an empty list, but a step asking the condition for one value then finds it absent, so the calling sequence is checked for it. An outcome the expression chooses only when the input is present declares it forced (`!`) instead, since validation does not read the expression. See [PipeCondition](pipe-controllers/PipeCondition.md).
- **PipeParallel** — combining under absence: a `Composite` output omits the absent component (with a ledger note); a structured output absorbs an absent branch into a non-required field as that field's declared default; a **required** field fed by a maybe-absent branch is rejected statically (`optional_branch_required_field`). A branch asking one value, with `nb_output = 1` or `multiple_output = false`, of a controller that can give a list is maybe-absent in the same cases as a step of a sequence asking for it, both for the combined output and for the name `add_each_output` stores. See [PipeParallel](pipe-controllers/PipeParallel.md).
- **PipeBatch** — an item that gives nothing keeps its slot, which holds a gap. Declared `X[]`, the batch leaves the gaps out, and fails when one is due to a failure; declared `X?[]`, it keeps them. See [PipeBatch](pipe-controllers/PipeBatch.md#when-an-item-gives-nothing).

### Binding steps under absence

A [binding step](pipe-controllers/PipeSequence.md#binding-steps) of a PipeSequence, `{ from = "delivery.note", result = "note" }`, can find nothing, and records it the way a pipe records an absent output:

- **The path reaches a field holding nothing.** When `delivery.note` holds nothing, or `invoice.scan.url` is read from an invoice with no `scan`, the result is recorded as **declared-absent**, and the reason names the binding step, the sequence and the segment that held nothing (`'invoice.scan'`). The step does not fail.
- **The root is absent.** When `delivery` is itself absent, for instance an optional method input the caller did not provide, the binding is **skipped** like a pipe whose plain input is absent, and its record chains to the root's own record, so the provenance runs from the result back to where the absence entered the flow.
- **A list result is never absent.** A binding that crosses a list drops the items holding nothing and may bind an empty list, and over an absent root it binds an empty list, keeping the skip as a note.

Statically, a single result is **maybe-absent** when its path walks a field that is not `required` and has no default, or, on a concept whose structure is a Python class, a field whose annotation admits `None` (`str | None`), even a required one. It then flows like any maybe-absent value: a later step reading it as a plain input may be lifted, a step reading it as `X?` runs with its guard, and a sequence ending with it, or with a step it may lift, declares its output `?` or is refused with `optional_not_handled`, whose message names the binding step as the absence origin. A `required` field, or one with a default, binds a value that is never absent.

## The Static Safety Net

You never discover an unhandled absence at run time. Validation walks every controller flow and computes, per slot, whether it is guaranteed present or maybe-absent — and requires every possible absence to reach an explicit sink (a `?` boundary, a guard, an absorbing field). The optionality error types:

| Error | Meaning |
|---|---|
| `optional_marker_invalid` | Grammar misuse: a marker on a list as a whole, `!` on an output, `??` on an input, or `X?[]` on a pipe that has no use for it. |
| `optional_not_handled` | A maybe-absent value escapes through a non-optional boundary. The message names the absence origin, the propagation path, and the fixes. A list that may hold failed items, given where `X[]` or a field is declared, is refused under it too. |
| `optional_output_required` | A `continue`-reachable PipeCondition without a `?` output. |
| `optional_input_unguarded` | An unguarded template reference to a declared-optional input, or to a field of an item of an input declared `X?[]`, an `output_filename` included, under the code `method.optional_unhandled`. |
| `optional_branch_required_field` | A maybe-absent parallel branch feeding a required structure field. |
| `optional_input_required_field` | A `from` path of a PipeCompose construct reading a declared-optional input into a required field, or under `list_to_dict_keyed_by`, or reading an input declared `X?[]` into any field, under the code `method.optional_unhandled`. |

Two more facts surface on the **valid** report (`pipelex validate`, the agent CLI, and the API) — the first about optionality, the second a mixed bag of advisories that the same report carries:

- **`liftable_pipes`** — every pipe that may be silently skipped at run time, with the slots whose absence triggers the skip and where that absence can come from. Implicit lifting is acceptable *because* it is visible at build time.
- **`warnings`** — advisory lints that never flip the verdict, spanning optionality and the intent-hint vocabulary alike. Every whole-bundle validate channel carries the same set — the protocol report, the agent CLI, and the bare CLI's `validate bundle` and `validate --all`. (`pipelex validate <PIPE_CODE>` makes no bundle-wide claim and prints none of them.)

    - `optional_force_redundant` — a `!` whose slot is guaranteed present in every analyzed flow, so the assertion can never fire and the marker is dead weight.
    - `input_presence_vacuous` — a **method input** (an input of the bundle's declared `main_pipe`) that must be supplied, but whose concept declares no required field. The empty object satisfies it, so the declaration enforces nothing and a caller cannot tell what to fill in. Either mark the input `?`, or give the concept a required field. See [Inline Structures](../concepts/inline-structures.md#all-optional-structures-and-the-input_presence_vacuous-lint).
    - `hint_unknown_key`, `hint_unknown_intent`, `hint_inapplicable_intent`, `hint_unknown_role`, `hint_inapplicable_role`, `hint_unknown_part`, `hint_inapplicable_part`, `hint_duplicate_part` — the intent-hints lints: a hint key this version of the standard does not define, an `intent`, `role` or `part` word outside its vocabulary, a known word on a site it does not apply to, and a part held once per record that two fields claim. Hints are non-normative, so the entry is preserved and only named.
    - `choice_option_dubious` — a list of plain `choices` that repeats a value or holds an empty one, which a person could not tell apart or pick.

## Best Practices

- **Declare `?` at the boundary you mean it.** An optional method input is a statement to your callers; an optional output is a statement to your consumers. Inside the flow, prefer letting plain pipes lift over sprinkling `?` everywhere — the skip semantics usually express "no input, no output" exactly.
- **Write `??` where the method is worth finishing without the value**, on the smallest pipe that can do without it. A `??` on the main pipe turns almost every failure into a completed run with no result.
- **Guard every optional reference in templates** with `@?` when you just want the content inserted, or `{% if %}` when the surrounding prose changes with presence.
- **Reserve `!` for genuine assertions** — places where your flow analysis says the value could be absent but you know better and want a loud failure rather than a skip. If the lint says it's redundant, remove it.
- **Check `liftable_pipes` when validating**: it is the list of "this may silently not run" — confirm each entry is intended.

## Related Documentation

- [Understanding Multiplicity](understanding-multiplicity.md) — the other axis of a slot's shape; plural absence is the empty list
- [PipeCondition](pipe-controllers/PipeCondition.md) — the `continue` outcome and its migration notes
- [PipeParallel](pipe-controllers/PipeParallel.md) — combining under absence
- [PipeBatch](pipe-controllers/PipeBatch.md) — a batch whose items may be skipped, or may fail
- [Execution Graph Tracing](../../under-the-hood/execution-graph-tracing.md) — skipped nodes, `skip_reason`, and optional data edges
- [Per-Pipe IO Contracts](../../under-the-hood/pipe-io-contracts.md) — how an input's marker is reported on `pipe_io_contracts` as the three-valued `presence`, and an output's as `plain`, `optional` or `tolerant`
