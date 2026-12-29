---
title: Validation & Dry Run
description: "Catch errors before they cost time and money. Validate .mthds files statically and dry-run pipelines with mocked LLM responses — no API calls required."
---

# Validation & Dry Run

Test your pipelines without making API calls.

## Overview

Pipelex provides multiple layers of validation to catch issues before they cost time and money. From static syntax checking to full dry-run execution with mocked responses, you can verify your methods at every stage of development.

## Pipeline Validation

Check pipeline syntax, structure, and compatibility without execution:

- **Syntax validation** — Catch MTHDS language errors via plxt linting
- **Structure validation** — Resolve pipe and concept references in the loaded library, refuse concepts whose structures form a cycle or whose fields name a concept that cannot be found, and verify each pipe's declared inputs against the concepts that operator accepts — plus a controller's declared output against what it actually produces (for a `PipeSequence`, its last step's output concept and multiplicity)
- **Input validation** — Ensure required inputs are provided and correctly typed, and that every variable a step reads is bound by the time that step runs
- **What each sequence step reads** — Follow each `PipeSequence` step by step and check every step against the concept and multiplicity of each name it reads, whichever declared input or earlier step stored it (`input_stuff_spec_mismatch`): a step reading a single `Page` where an extraction stored `Page[]` is refused before anything runs
- **Declared inputs are read** — For `PipeLLM`, `PipeCompose`, `PipeSearch`, `PipeImgGen`, `PipeJudge` and `PipeSpeechGen`, every variable a template reads must be declared in `inputs` (`missing_input_variable`), and every declared input must be read by one of the pipe's templates (`extraneous_input_variable`): the prompt and system prompt of a `PipeLLM`, the template or the construct of a `PipeCompose`, the prompt of a `PipeSearch`, the prompt and negative prompt of a `PipeImgGen`, the prompt and question of a `PipeJudge`, the text of a `PipeSpeechGen`, and the `output_filename` of a step that sets one. An unread input is refused on the pipe that declares it, before any controller above it is asked to supply it. A `PipeJudge`'s question presents no file, so an `Image` or a `Document` it reads is refused as `input_stuff_spec_mismatch`: only its prompt presents files to the judging model. A name the template sets with `{% set %}` is its own, not an input, from that statement on: after an `{% if %}` it stays set only when every branch sets it, the `{% else %}` included, so a name only some branches set is read from the input of that name on the other paths; and a loop, a macro or a block keeps what it sets to its own body.

A pipe that references a sub-pipe from a package that isn't loaded is reported as **skipped** rather than validated, so a passing run is not proof that every cross-package dependency resolves.

!!! note "Steps read from working memory, not from the previous step"
    A `PipeSequence` step resolves its inputs by name from working memory. They may come from the pipeline's inputs or from any earlier step — not necessarily the one immediately before it. Validation therefore follows each name through the sequence rather than matching one step's output to the next step's input: it checks that each name is bound when the step runs, and that the value last stored under it has the concept and multiplicity the step reads. A refined concept satisfies a step reading its parent, a batched step always stores a list, a step calling a nested controller is held to the inputs it declares, and a name a pipe that does not resolve at validation stored, or a value a pipe step stores as `Anything`, such as the result of a condition whose outcomes produce different concepts, is assumed to hold the concept the step reads. See [PipeSequence](../building-methods/pipes/pipe-controllers/PipeSequence.md#what-each-step-reads).

## Dry Run Mode

Execute pipelines with mocked LLM responses to test pipeline logic, data flow, and orchestration without making API calls.

- **Mock generation** — Format-compliant mock values for constrained fields, including structured outputs, and the same ones on every dry run
- **Judgments rendered, not answered** — A dry `PipeJudge` renders its evidence prompt and its questions as a live run does, then answers each with a mock verdict of the right kind carrying no probability; on a scale whose levels carry labels, the mock level carries its declared label
- **Configurable mock behavior** — Control the length of mock text, the number of items in mock lists, the number of pages a mock extraction returns, and the image URLs mock images use
- **Full pipeline execution** — Working memory, controllers, and data flow all work as in production
- **No credentials needed** — A dry run boots without inference credentials, on both `pipelex run --dry-run` and `pipelex-agent run --dry-run`, and so does `pipelex validate`. Such a boot loads every enabled backend with all its models but resolves none of their keys, so validation and dry runs give the same verdict on a machine that holds no key at all as on one that holds them all: presets, the default models and a bare handle such as `model = "gpt-4o-mini"` resolve alike

### One Method, One Verdict

A dry run gives the same method the same mock values every time: on every validation, every machine and every day. So a method that is valid stays valid until you change it, and one that is refused is refused each time, with the same error.

The values are chosen so that an ordinary template works with them:

- Numbers are small, whole and positive, so a loop up to a number iterates and a division by it succeeds. A bounded field gets a value its bounds allow.
- Numbers and dates increase in the order the structure declares them, so a loop from `first_day` to `last_day` iterates when `first_day` is declared first. The mock inputs of a method increase in the order its main pipe declares them.
- The same field gets different values in neighbouring steps of a sequence, branches of a parallel and items of a batch, even when they run the same pipe. A number or a date without bounds is never the same in an input and in a step's output.

### What a Dry Run Does Not Reach

A dry run executes your method once, with one set of values, and a fault they do not reach is not reported. In particular:

- **A template branch the mock does not take.** An `{% if %}` that tests a number, a choice or a text runs one of its branches. A `PipeCondition` is different: a dry run runs the pipe of each of its outcomes.
- **Unusual numbers.** Fractional, zero, negative and very large numbers are used only when the field's bounds or examples ask for them. A template dividing by a count that can be zero passes the dry run and fails the live run that meets a zero.
- **A loop between two dates or two numbers whose end is declared before its start.** The end is then the lower of the two, and the loop runs zero times. Declare the start first.

To make a dry run try another value, state it on the field:

```toml
[concept.Stay.structure]
first_day = { type = "date", description = "The first day of the stay", required = true }
last_day = { type = "date", description = "The last day of the stay", required = true }
nb_guests = { type = "integer", description = "How many guests", minimum = 1, maximum = 12 }
discount = { type = "number", description = "The discount", unit = "percent", examples = [12.5] }
```

A field with `examples` takes one of them, so a single example is the value the dry run uses. `minimum` and `maximum` keep the value between them. Both also describe the field to the model in a live run, and a bound is enforced on its answers, so state only what is true of the field. See [Contract Facts](../building-methods/concepts/inline-structures.md#contract-facts).

!!! warning "Dividing by the difference of two values"
    A template that divides by the difference of two values from a narrow range, such as two ratings from 1 to 5, can be refused: the two mocks may be equal, and so may the values of a real run. Two numbers without bounds rarely coincide, but they can when their steps are far apart or run under different controllers. Test for it: `{% if first.rating != second.rating %}…{% endif %}`.

!!! warning "Dividing by a rounded or a bounded number"
    Mock numbers are small, so a template that divides by a number converted to a larger unit, such as `{{ clip.words / (clip.seconds // 60) }}`, can be refused, as it would be on a real clip of 45 seconds. Declare the least value the field takes, such as `minimum = 60`, or an example, such as `examples = [240]`.

    A value from a narrow range can be one of its ends, so `{{ 1 / (5 - review.stars) }}` can be refused for a rating from 1 to 5, as it would be on a real rating of 5. Give the field an example inside the range, such as `examples = [3]`, and test for the end in the template if a real value can reach it.

How the values are chosen is described in [Dry Run Mock Generation](../under-the-hood/dry-run-mock-generation.md).

## Values That Name a File

A step can produce a `Text`, `Markdown`, `Html` or `JSON` value that names a file rather than holding its text, such as a `PipeCompose` whose construct sets `url`, and a later step reads the text at that address when the method runs. Validation judges the later step on a stand-in: the mock a declared `Text` input gets, or, for a `JSON` value, the mock a declared `JSON` input gets. So the verdict is about the method alone, and is the same on every machine.

A step that depends on what such a file holds is therefore judged on the stand-in, as it is judged when the same value is a declared input. A template that reads a nested key of the JSON, or a given position of a split text, does not find it in the stand-in and is reported as failing its dry run. Such a step reads what may be missing with a condition or the `default` filter, which also serves a live run whose file differs. Whether the file is there does not change the verdict: a run is what tells.

The files of the method itself, such as a `PipeDocGen` step's template, are loaded and checked from its [method tree](../building-methods/method-trees.md). A live run reads its values, and so does a run with `--dry-run` alone.

With `--dry-run --mock-inputs`, a run on the direct orchestrator uses the same stand-ins for the files the method names. You may still give some of the inputs, and those are read: an address is yours when it stands, whole, somewhere in the inputs you gave, so a step that copies it into another value reads it too, while a step that builds a new address from it, or takes one from the content of a file you gave, gets a stand-in.

## Allowed-to-Fail Pipes

List pipes in `inference.dry_run.allowed_to_fail_pipes` so dry-run validation can tolerate expected failures without failing the overall validation pass. Name each one by its namespaced ref, `<domain>.<pipe_code>`, such as `invoicing.extract_totals`: a bare pipe code matches nothing.

## CLI Usage

- `pipelex validate bundle my_bundle.mthds` — Static validation, then a dry run of every pipe in the bundle
- `pipelex validate pipe my_pipe` — The same for one pipe
- `pipelex run pipe my_pipe --dry-run` — Dry run execution
- `pipelex run pipe my_pipe --dry-run --mock-inputs` — Generate synthetic inputs for those you do not give ([what the run reads](#values-that-name-a-file))

For configuration details, see [Dry Run Configuration](../configuration/config-pipeline-validation/dry-run-config.md).

Dry run is one of two run modes (live, dry run), each of which works in-process or distributed on a durable backend — see [Run Modes & Backends](../building-methods/pipes/run-modes-and-backends.md) for the full matrix.
