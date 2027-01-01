---
title: "Work Policy Plugins"
description: "The question Pipelex asks before costly work, how a plugin answers it, how a place in the runtime asks it from any kind of code, how a refusal reaches the caller, and how a plugin caps the memory of the processes Pipelex starts."
---

# Work Policy Plugins

Some work costs memory or time in proportion to what a method or its inputs ask for, such as fetching a method package. Before a place in the runtime does such work, it asks the process's **work policy** whether the work may go on, saying which place it is, what the work is about to spend and for whom it is done. One plugin may claim the policy. It lets the work pass, or refuses it with a reason and advice that reach the caller as a coded error.

Pipelex defines the question and nothing else: which work to refuse, and past which amount, is the plugin's alone. When no plugin claims the policy, every question passes at once.

The whole seam is in `pipelex/system/work_policy.py`. Installing a policy limits only the work whose code asks it, by calling `check_work`: the question and each place that asks it are separate changes, and the changelog names a place when it starts asking.

---

## Answering: write a policy

A policy is a callable that takes a `WorkRequest` and returns a `WorkRefusal`, or `None` to let the work pass. A plugin claims it with `claim_work_policy`, giving a factory that boot calls once:

```python
from pipelex.plugins.registrar import PluginRegistrar
from pipelex.system.work_policy import WorkMeasure, WorkPlace, WorkPolicyFn, WorkRefusal, WorkRequest


def make_work_policy() -> WorkPolicyFn:
    max_package_bytes = read_my_settings().max_package_bytes

    def policy(request: WorkRequest, /) -> WorkRefusal | None:
        match request.place:
            case WorkPlace.METHOD_PACKAGE_FETCH:
                if request.amounts.get(WorkMeasure.BYTES, 0) > max_package_bytes:
                    return WorkRefusal(
                        reason=f"A method package may hold at most {max_package_bytes} bytes here.",
                        advice="Remove the large files from the package, then publish it again.",
                    )
            case _:
                pass
        return None

    return policy


class MyWorkPolicyPlugin:
    name = "my_work_policy"
    targets_api = 19

    def register(self, registrar: PluginRegistrar) -> None:
        registrar.claim_work_policy(make_work_policy)
```

Publish the plugin under the `pipelex.plugins.kernel` entry-point group, since a policy names nothing of the interpreter layer. An interpreter-layer plugin may claim it too. The claim is a hub slot: one plugin holds it, a second claim stops the boot naming both plugins, and it does not depend on which orchestrator the process boots under.

### What the request holds

| field | what it says |
| --- | --- |
| `place` | The place asking, a `WorkPlace`. |
| `amounts` | What the work will have spent in all if it goes on, by `WorkMeasure` (`bytes`, `characters`, `comparisons`, `items`, `item_bytes`, `seconds`, `values`). It is the total of the piece of work, what it already spent included, so a policy compares it with a limit and keeps no tally. `item_bytes` alone is no total: it is the size of the one item about to be worked on. |
| `caller_identity` | The `CallerIdentity` the work is done for, its `user_id` and the `extras` the host attached to the run, or `None` when the host stated none. |

Read an amount with `.get()`, since a place states only what it knows before it spends it. Let a place or a measure you do not know pass: a Pipelex release may add one without raising `PLUGIN_API_VERSION`.

### The places that ask

| place | when it asks, and what its amounts count |
| --- | --- |
| `method_repository_clone` | Before git starts to download from the repository of a method package, and several times a second while it does. `bytes` is what git has downloaded so far, compressed as it was sent, so `0` at first. A refusal stops the download. |
| `method_package_fetch` | Once the package is found in its repository. First `items`, the files it holds, before any is downloaded; then `items` and `bytes`, their size as written, before any is written. |
| `method_fetch_queue` | Before a package missing while a method loads waits for its turn to be fetched. `items` is how many such fetches the caller has running or waiting in this process, this one included. |
| `pdf_text` | Before the built-in extraction reads the text of each page of a PDF, and again once the page's length is known. `items` is the pages of the document, `characters` those the pages read and the next one hold, what lies outside a page's edges included, and `seconds` the time the pages read so far took. It also asks each second that a page takes, with that page's time counted. |
| `extracted_images` | Before an extraction keeps each image: as the built-in extraction reads it from a PDF, and again as it is fetched, when a model's answer names it by URL, and stored. The built-in extraction also asks before it looks for images in each page of the PDF, while it goes through a page of many objects, and each second that a page takes. `items` is the images, each place that shows one counted, `bytes` what they hold, the same image counted once, and `seconds` the time taken so far to look for them and to keep them. |
| `converted_pdf` | As the PDF that a Gotenberg converter made from an Office file arrives, before each part of it is kept. `bytes` is what is kept, that part included. A refusal closes the connection, and nothing of the PDF is kept. The `soffice` backend does not ask. |
| `print_files` | Before each file a printed document names is read, and once it is. `items` is the files, this one included, and `bytes` what those read hold. An image the layout shows several times is read and counted once. |
| `document_prints` | Before a document is printed, ahead of its template and images being read. `items` is how many prints the caller has working or waiting in this process, this one included, and `bytes` what the files read for those prints hold together. Then as each file is read, the document's template or one it names, with `bytes` alone, this file included. |
| `archive_entries` | Before the directory of a zip archive is read, as a spreadsheet or an Office template is opened, whether a run input, the host or the method gives it. `items` is the entries the directory lists, and may be a few more when the archive holds another one. |
| `filled_formulas` | As a formula a workbook states once is written in the cells it fills, about every 100,000 bytes, and once they are all written. `bytes` is the text written, the next cell's included. |
| `concept_classes` | Before the structure classes of a method's concepts are built, once for each package loaded with it and once for the method. A method whose classes the process kept from an earlier load asks nothing. `items`: the concepts built, each with the fields and hints it holds and the concepts it refines. A concept refining another holds its fields too, so they are counted again for it, and one that is only described holds those of a text. |
| `python_parse` | Before each Python file a method ships is parsed, without being run: when it is checked for structure classes, which a sandbox-hosted deployment does to every method and any other to a package it fetches, when its syntax is checked, and when a `PipeFunc` step looks for its function. Each of the three adds up its own files. `bytes`: the source parsed. `items`: the files parsed. `item_bytes`: the source of the file about to be parsed, since its syntax tree is held whole. |
| `close_names` | Before the declared names close to a name that names nothing are looked for, to suggest them. `items`: the pairs compared, each missing name with every declared one. |
| `crate_normalization` | Before each concept is given what it inherits, in the crate that `/v1/resolve`, `/v1/codegen` and `/v1/pipe-io` read. `items`: the JSON values of the fields and hints copied to the concepts inheriting them, at each. `characters`: their texts and keys. |
| `hint_warnings` | Before the misplaced hints of one concept, field, pipe or input are reported. `items`: the warnings of the method. `characters`: their messages and the names locating them. |
| `pipe_forms` | Before the input or output form of each pipe is kept. The input forms and the output forms are two totals. `items`: the JSON values the forms write, a concept two pipes share counted at both. `characters`: their texts and keys. |
| `pipe_io_contracts` | Before the JSON schema of each input and output is written in the contracts of the pipes. `items`: the JSON values the schemas write, at each place holding them. `characters`: their texts and keys. |
| `file_input_checks` | Before the files given to a run are checked against the steps that read them. `items`: the pairs of a file and a step reading its input. |
| `manifest_examples` | Before the example files a method's manifest names are read. `items`: the files. `bytes`: their size. |
| `value_binding` | Before a `PipeSequence` binding step copies the value it binds. `values`: the values the run's bindings copied in all. |
| `branch_fan_out` | Before a `PipeBatch` or a `PipeParallel` makes its first branch. `items`: the branches the run started in all. `values`: the values copied for them in all. |
| `live_branches` | Before one branch starts beside those at work. `items`: the run's branches at work at once. `values`: the values they started with a copy of. |
| `stored_json_parse` | Before a stored JSON text is parsed into a value, and while its values are counted. A function's stored inputs that its host loads within a `StoredValuesBudget` are held to that budget instead. `values`: the JSON values, an object's keys left out, of every tree the run parsed. |
| `run_memory` | Before a run goes on with what a step gave, once its operator ends, and before it keeps a stored text or parses a stored JSON value. `values`: what the run's steps gave and the values it parsed, in all, a part that several steps give counted at each. `characters`: the texts they hold and the texts read, in all. What a later step replaces stays counted. |
| `input_contract_check` | Before a run's input is checked against the options, patterns and bounds its method declares. `items`: the values checked for the run's inputs. `characters`: the texts they hold. |
| `pattern_search` | Before a text is searched for the `pattern` its field, input or concept declares: an input of a run, a value a step produced or typed again, an example or a default of the method, or a mock text a dry run tries. `characters`: those of that one text, never a running total. `comparisons`: those characters times about how many comparisons each takes at the widest places of the pattern, since the engine tests a character against the members of a class one by one. A listed character counts one, a range six, and an escape such as `\d` or a POSIX class fourteen; where the pattern ignores case (`(?i)`), four, eight and thirty. The two widest places of a sequence count together, as do the branches of an alternation that are one character or one class each. All the characters and classes a match may start with count together when they are more. Characters written one after another are searched for as one text, so where they repeat themselves they count as many times as they repeat: `aaaa` counts four and `ababab` three. A long repetition of this kind also adds an amount that does not depend on the text, for what the engine works out once before it searches for it. The time a search takes past its limit follows this amount, which is an estimate: it may count far more than an ordinary search does. A text already refused for its length asks nothing, and neither does one whose search time is already spent. |
| `pattern_compile` | Before the `pattern` a field or an input declares is compiled, as a method loads. A pattern Python's `re` or the bound on written-out positions refuses asks nothing; one that only the search engine refuses, such as `[[:unknown:]]`, is asked about first, since compiling it is what tells. `items`: the different patterns of the load, those of the packages loaded with the method included. `characters`: what they hold together once the engine wrote their repeats out. A character, an escape, a group and a repeat count one each and a character class the characters it is written with; a repeated part counts for each copy the engine makes of it, one for each repeat its lower count asks for and one for the further ones, so `(?:ab)+` holds two copies of `(?:ab)`, and the copies of nested repeats are multiplied. A pattern counts its length at least, and thousands of groups count more than one each. Outside a load, as when a value is checked, it asks about the one pattern alone. |
| `stored_output_rendering` | Before a run's output is written as Markdown and HTML. `characters`: about what its stored values write, counted at each place that holds one. |
| `trace_events_read` | Before the trace events of a run are read back, and before each further page of them. `bytes`: the size of the events read. `items`: how many, when that is known before they are decoded. |
| `function_response_read` | Before the answer of a function run in another process is read, one answer at a time. `values`: the values of the memory it returned. `bytes`: the size of the report of its failure. A question states one of the two. |
| `span_content` | Before a prompt, an answer, or a pipe's inputs or output is recorded on a trace span. `characters`: about what the run's spans hold in all, with this content whole even when it is then cut. |
| `prompt_files` | Before the images and documents a prompt references are numbered, list by list, and again once its templates are rendered, when they presented more images, found by `with_images` or printed in a loop. `items`: the files one prompt references, a file referenced twice counted twice, with those images added. Every document a loop could print is counted before the render, printed or not, since each may have to be converted first; an image read in a loop is counted only once printed. |
| `construct_texts` | Before each template field of a `PipeCompose` construct is rendered, and once its text is known. `items`: the template fields rendered, those of nested tables included. `characters`: the texts they rendered to. |
| `construct_copies` | Before a `PipeCompose` construct writes a value out to build it again as another concept's structure, once for a whole list. `values`: the values the construct writes out in all, those written out to check an item against another class included, a shared part counted at each place holding it. |
| `judgment_questions` | Before each question of a `PipeJudge` is rendered, and once its text is known. `items`: the questions rendered. `characters`: the texts they rendered to. |
| `input_shapes` | Before the inputs of a `PipeDocGen` step are handed to a template checker or a print engine, asked as each input is described. `items`: the fields and list items described, counted for each input and at each place holding them. `characters`: their names, titles and descriptions. When the step is refused because no list of its data can fill its table or range, it asks again as the refusal is written, with the `characters` alone of the text naming those lists. |
| `structured_text` | As a value written as indented JSON or as Markdown grows by another stretch of text, and once at its end; for `graphspec.json`, once before it is written. `characters`: the text of that one value, its indentation included, the items of a list output counted together. |

The amounts of `value_binding` and of the places under it in the table, down to `span_content`, are totals for the run, unless the row says otherwise. Those of `prompt_files` and of the places under it are totals for one step, unless the row says otherwise. A run spread over several processes is counted in each of them on its own.

A value, in `values`, is each object, list, mapping, mapping key and scalar of a tree, which is what copying the tree costs. The `characters` of a tree about to be written are those of its texts, its mapping keys and its field names, with one for any other value.

`method_repository_clone` and `method_package_fetch` are asked by every fetch: a package a method calls by address, a `method_ref` sent to the API server, and a method named by address at the command line. That last one is fetched before Pipelex boots, so no plugin holds the policy yet and the fetch goes on.

Where a load holds a copy of a pinned tag and the policy refuses to check the tag again, that copy is used, as when the repository cannot be reached.

The places a method asks while it loads or is validated, from `concept_classes` to `manifest_examples`, state the totals of that one load or validation. A run that keeps its graph writes `pipe_forms` and `pipe_io_contracts` once it has ended, too late to refuse them, so its setup asks both questions before the run starts.

### What a policy must hold to

- **It answers from memory.** It is called synchronously, often on the event loop and sometimes from several threads at once, so it never blocks, awaits, or reads a file, a socket or a clock. The factory is where to read settings: it runs at boot, once the secrets provider is up.
- **It answers the same request the same way for as long as the process lives**, and keeps no tally. A place may ask again about the same work, in a loop or on a retry.
- **It returns a refusal, never raises one.** An exception it raises is a fault of the plugin: it reaches the place as it is, and the work does not go on. The one exception is a run that keeps its graph, which asks at its setup about the forms and the contracts it writes once it ends: a fault there is logged and the run goes on, since a failure to describe a method never stops a run of it.
- **It writes for the caller.** `reason` says which limit was met and `advice` what to change, each as a complete sentence, and the caller reads both.

---

## Asking: check a place

A place asks right before the work, once it has made that work as cheap as it can:

```python
from pipelex.system.work_policy import WorkMeasure, WorkPlace, check_work

check_work(
    place=WorkPlace.METHOD_PACKAGE_FETCH,
    amounts={WorkMeasure.BYTES: total_bytes, WorkMeasure.ITEMS: file_count},
)
```

`check_work` returns when the work may go on and raises `WorkRefusedError` when it may not. It is one plain call everywhere:

- **In synchronous and asynchronous code**, it is the same call, with nothing to await.
- **In a loop**, state the running total with the next step included, and ask before that step. When counting the amount is itself costly, guard the count with `has_work_policy()`, which is false when nobody will answer. In a tight loop, ask once every so many steps rather than at each.
- **Before a subprocess**, ask in the parent, before starting it. The policy is held by the process that booted the runtime, and a child process does not hold it, so a question asked there passes. When only the child can measure the work, it reports the amount to the parent, which asks. How much memory the child may hold is [another question](#capping-the-memory-of-a-process), answered before it starts.
- **In an activity of a distributed worker**, ask as anywhere else: the worker booted the runtime and holds the policy.
- **In workflow code that an orchestrator replays**, as Temporal does, the policy of the process is never asked. The replay may run on a worker whose policy holds another limit, and a refusal the first execution did not meet departs from the recorded history. There the question goes to [the policy the run carries](#a-policy-carried-by-a-run). Work done in an activity is asked about in the activity, whose outcome the orchestrator records.

The caller is read from the ambient `CallerIdentity`, which is current during a pipe run, a run's setup and a validation, and which follows the work into `asyncio.to_thread`, a task and the method-load pool. A bare executor or thread does not copy the context, and a distributed leaf runs with no pipe around it: a place reached that way passes `caller_identity=CallerIdentity.make_from_run_metadata(run_metadata=job_metadata.run_metadata)`, or its host opens `scoped_caller_identity` around it. The delivery of a run's results is one: `PipeRun` opens the scope around it, and a host that delivers in an activity of its own opens it there.

**A new place adds its member to `WorkPlace` in the change that makes it ask**, with a comment saying what each amount counts, and a new unit is a member of `WorkMeasure`. A place never decides by itself: it states amounts and lets the refusal through.

**A place that only adds a reading of a result the run already has writes the refusal where the reader looks**, rather than fail a run that succeeded. `stored_output_rendering` puts the reason and the advice in the Markdown and HTML files, whose JSON keeps the references. `trace_events_read` reports them as the graph's and the usage's assembly error. `span_content` records them on the span in place of the content. When `structured_text` is refused for a run's output or for its graph files, the JSON is written without indentation, a Markdown or HTML made of that text holds the reason and the advice, and so does the print of a step's output on a terminal.

**`pattern_search` turns the refusal into an ordinary refusal of the value, where something the caller wrote holds it.** A run's input is refused as `input.invalid`, naming the input and the field, a structure's validation names the field, and an example or a default is refused with its method as `method.contract_fact_invalid`. The reason and the advice stand in the sentence that says why the value breaks its `pattern`, where those of a broken length or bound stand: the error's message or its cause, which whoever runs the runtime reads. The problem an API caller reads of a refused input names the input and the field, as for any other constraint, and holds the policy's words beside them: its `errors` has one item, `pipelex.deployment.work_refused`, with the `reason`, the `advice` and the field in its `location` (`pipelex/core/concepts/refused_search.py`). A row of a table a `PipeStructure` step reads is refused the same way, since the file at fault is an input. No other broken constraint adds an item, since its reason may quote the pattern or the value.

A value a step makes has no input to name, so there the refusal goes through as at any other place, and the run ends with `pipelex.deployment.work_refused`: an object a model writes, which is not asked for again, a structure a `construct` builds, the results a `PipeParallel` combines, a value a `PipeFunc` returns, and a value of the run's memory typed again in another process. A value a function builds while it runs is refused the same way when the function runs in this process and lets the validation error out; a function that runs in another process reports what it raised, `pipe.function_raised`. In the code, the search budget of a step's value lets the refusal out (`PatternSearchBudget.lets_work_refusals_out`), and an answer's refusal is read from its validation error (`work_refusal_under`). Any other broken constraint of a step's value keeps the step's own code, and a model is still asked again for it.

**A place reached both from a process that runs a pipe and from workflow code**, such as a pipe controller or a construct, guards its count and its question with `is_work_policy_askable()`, which is false when nobody answers the current code. `has_work_policy()` speaks of the process alone, so it guards only a place that no workflow code reaches.

### A policy carried by a run

A host whose orchestrator replays its workflow code opens `scoped_run_work_policy` around the run, in that code, with a policy that answers from what the run carries:

```python
from pipelex.system.work_policy import scoped_run_work_policy

with scoped_run_work_policy(policy=make_policy_from(limits=workflow_argument.work_limits)):
    ...  # run the pipe
```

- **It answers from the request and from what travels with the run**, such as its start argument, and never from the settings, the environment or the state of the process. A replay on another worker then receives the same answers at the same points.
- **Workflow code asks it, and nothing else does.** Outside workflow code, activities included, the policy of the process answers, whether or not a run's policy is open.
- **It answers one workflow.** A branch the host runs as a workflow of its own opens its own scope, from what its own start argument carries, and counts its own totals. The workflow that receives the branch's output calls `ask_to_hold_result` (`pipelex/core/stuffs/run_memory.py`) on its content, so that `run_memory` counts what comes back.
- **A refusal is raised in the workflow code**, as `WorkRefusedError`. The host declares it as an error that ends the workflow, as it does for any `PipelexError`, so that the orchestrator does not retry it.

---

## How a refusal reaches the caller

`WorkRefusedError` (`pipelex/system/exceptions.py`) carries [`pipelex.deployment.work_refused`](../errors/pipelex/deployment/work_refused.md), an HTTP 422 that is never retried. Its parameters are the `place`, the policy's `reason` and its `advice`, and its sentence states both.

Like every [coded error](error-model.md), it keeps its code through the wrappers that take their cause's code and across a worker boundary. Raised while a method loads or validates, it is the method's to fix, so it becomes an item of the invalid verdict, whose message holds the reason and the advice. A place that catches broad exceptions around its work lets this one through. The API server checks the Python a request sends before it loads the method, so a refusal of that check answers the request with the 422 itself.

---

## Capping the memory of a process

The amounts of a work policy are known before the work is done. The memory that some work takes is not, so Pipelex does that work in a process of its own, started for it and gone when it ends:

| place | the work |
| --- | --- |
| `pdf_reading_process` | Reading one PDF with PDFium: its text and its embedded images when the extraction is the built-in one, its page views, or how many pages it has. |
| `document_print_process` | Printing one document, asked by a print engine that prints in a process of its own. No engine Pipelex ships does. |

One plugin may say how much memory such a process may hold. It claims the answer with `claim_process_memory`, giving a factory that boot calls once, and under the same terms as the work policy: any plugin may claim it, one holds it, and a plugin may hold both.

```python
from pipelex.plugins.registrar import PluginRegistrar
from pipelex.system.process_memory import ProcessMemoryCap, ProcessMemoryFn, ProcessMemoryRequest, ProcessPlace
from pipelex.system.work_policy import WorkRefusal


def make_process_memory() -> ProcessMemoryFn:
    max_pdf_bytes = read_my_settings().max_pdf_bytes

    def process_memory(request: ProcessMemoryRequest, /) -> ProcessMemoryCap | None:
        match request.place:
            case ProcessPlace.PDF_READING_PROCESS:
                return ProcessMemoryCap(
                    max_bytes=max_pdf_bytes,
                    refusal=WorkRefusal(
                        reason="Reading this PDF takes more memory than a run may use here.",
                        advice="Split the PDF into documents with fewer pages, or make its images smaller.",
                    ),
                )
            case _:
                return None

    return process_memory


class MyProcessMemoryPlugin:
    name = "my_process_memory"
    targets_api = 19

    def register(self, registrar: PluginRegistrar) -> None:
        registrar.claim_process_memory(make_process_memory)
```

The function is asked before each process starts, with the `place` and the `caller_identity`, and `None` sets no cap. When nothing claims it, no process has one. `max_bytes` counts all the memory the process holds, what it loads to start included, which is a few tens of megabytes for a PDF. It bounds one process: several may run at once.

**Past its cap the process ends itself**, and the step fails with `pipelex.deployment.work_refused`, whose parameters are the place and the cap's reason and advice. It watches the memory it holds rather than have the system refuse it memory, because a library that is refused some may leave out what it was for, such as an image on a page view, and go on without an error. So it may pass the cap by a few megabytes before it ends.

**The cap holds on Linux**, where a process can read how much memory it holds. On macOS and Windows the process runs without a cap, and the runtime logs a warning at boot when a plugin claims the answer.

**A reading with a cap is never done without its process.** Where Pipelex cannot start a process to read a PDF, it reads the PDF in its own, but not when the plugin gives a cap: the step then fails with `runtime.unexpected`.

What an operator sees when the machine itself runs out of memory, with or without a cap, is in [The process a PDF is read in](../building-methods/pipes/pipe-operators/PipeExtract.md#the-process-a-pdf-is-read-in).

A print engine that starts a process of its own applies the same terms by starting it with `ChildProcess` (`pipelex/system/child_process.py`).

## Related

- [Error Model](error-model.md): how a coded error is built and reported.
- [Orchestrator Plugins](orchestrator-plugins.md): the other hub slots, and what a distributed host provides.
- [Hub Layering](../contribute/hub-layering.md): why the policy's slot sits below both hubs.
