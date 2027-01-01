---
title: "PipeLLM Operator"
description: "PipeLLM is Pipelex's core operator for calling LLMs — supports text generation, summarization, classification, structured outputs, vision models, and document processing."
---

# PipeLLM

`PipeLLM` is the core operator in Pipelex for leveraging Large Language Models (LLMs). It can be used for a wide range of tasks, including text generation, summarization, classification, and structured data extraction.

## How it works

At its core, `PipeLLM` constructs a detailed prompt from various inputs and templates, sends it to a specified LLM, and processes the output. It can produce simple text or complex structured data (in the form of Pydantic models).

For structured outputs, you have two options:

1. **Direct (default)** — `PipeLLM` asks the LLM to fill the target Pydantic schema in a single call. Fast and cheap; relies on the model's structured-output quality.
2. **Preliminary text** — set `structuring_method = "preliminary_text"`. Pipelex rewrites the pipe at load time into a `PipeSequence` of two pipes: a `PipeLLM` that produces free-form text, then a [`PipeStructure`](./PipeStructure.md) that turns that text into the target concept. Two LLM calls per invocation, but the prose stage is unconstrained by JSON. See [Structuring Method (preliminary_text)](#structuring-method-preliminary-text) below.

If you already have text from elsewhere (a PDF extraction, a search result, an upstream pipe), call [`PipeStructure`](./PipeStructure.md) directly — there's no need to wrap a `PipeLLM` around it.

Every input the pipe declares must be read by `prompt` or `system_prompt`, and every variable they read must be declared in `inputs`. Validation refuses an input neither prompt reads as `extraneous_input_variable`, naming the input, so you either reference it in a prompt or remove it from `inputs`; an undeclared variable is refused as `missing_input_variable`. A name a prompt sets with `{% set %}` is its own, not an input, from that statement on: after an `{% if %}` it stays set only when every branch sets it, the `{% else %}` included, so a name only some branches set is read from the input of that name on the other paths; and a loop, a macro or a block keeps what it sets to its own body.

## Working with Images (Vision Language Models)

`PipeLLM` supports Vision Language Models (VLMs) that can process both text and images. To use images in your prompts:

### Basic Image Input

Images must be declared in the `inputs` section of your pipe definition. The image will be automatically passed to the VLM along with your text prompt.

```toml
[pipe.describe_image]
type = "PipeLLM"
description = "Describe an image"
inputs = { image = "Image" }
output = "VisualDescription"
prompt = """
Describe the provided image in great detail: $image
"""
```

!!! important "Image Variable Tagging"
    It is necessary to tag image variables with `@image` or `$image`, just like with regular objects. This works in both `prompt` and `system_prompt`.

**Flexible Image Inputs**

You can use any concept that refines `Image` as an input, and choose descriptive variable names that fit your use case:

```toml
[pipe.analyze_wedding]
type = "PipeLLM"
description = "Analyze wedding photo"
inputs = { wedding_photo = "Photo" }
output = "PhotoAnalysis"
prompt = """
Analyze this wedding photo and describe the key moments captured: $wedding_photo
"""
```

### Images as Sub-attributes of Structured Content

When working with structured content that contains image fields (like `Page`, which has a `page_view` field), declare the structured value with its whole concept in `inputs`, and read the image field through it in the prompt:

```toml
[pipe.analyze_page_view]
type = "PipeLLM"
description = "Analyze the visual layout of a page"
inputs = { page = "Page" }
output = "LayoutAnalysis"
prompt = """
Analyze the visual layout and design elements of this page:
@page.page_view

Focus on typography, spacing, and overall composition.
"""
```

In this example:

- `page` is the input variable, declared with its whole concept, `Page`
- `page_view` is the `Image` field within the `Page` structure
- The path `page.page_view` reads that field through `page`, and because the concept the path reaches is `Image`, Pipelex attaches it to the model call as an image

An input name is always a plain name: a key such as `"page.page_view" = "Image"` is refused as `invalid_input_name`. When a pipe should receive only the field, under a name of its own, the calling sequence binds the field with a binding step, `{ from = "page.page_view", result = "page_view" }`, and the pipe declares `page_view = "Image"`.

A field holding a list of images is read the same way: `$page.text_and_images.images` sends every image of the list and prints their numbers, `[Image 1], [Image 2]`.

An image field follows the rules of a [document field](#documents-inside-a-structured-input). It is sent where the prompt prints the field itself: a check that it is there, a count, or a loop that reads only captions sends nothing. A field that holds no image sends nothing either, so guard an optional one: `{% if page.page_view %}$page.page_view{% endif %}`. An image printed in a loop over a list is sent too: see [Files printed in a loop](#files-printed-in-a-loop).

### Pages and Structures Holding Images

A `Page` printed whole, with `@page` or `$page`, is written as its text. Its images and its page view are neither sent nor mentioned, and a `Page[]` is written the same way, page after page. To send the images too, use the `with_images` filter:

```toml
[pipe.describe_page]
type = "PipeLLM"
description = "Describe a page and its pictures"
inputs = { page = "Page" }
output = "Text"
prompt = """
Describe this page and its pictures:

{{ page | with_images }}
"""
```

To give the model something about the images without sending them, such as their captions, loop over them:

```jinja2
$page
{% for image in page.text_and_images.images %}
- {{ image.caption }}: {{ image.url }}
{% endfor %}
```

Any other structure printed whole is written field by field. An image, a document or a recording it holds is written as its address and what describes it, such as its caption or its title. Its `public_url`, which may be a signed link, is left out.

### Multiple Images

You can include multiple images in a single prompt by listing them in the inputs:

```toml
[pipe.compare_images]
type = "PipeLLM"
description = "Compare two images"
inputs = { 
    first_image = "Image",
    second_image = "Image"
}
output = "ImageComparison"
prompt = """
Compare these two images and describe their similarities and differences: $first_image and $second_image
"""
```

### Combining Text and Image Inputs

You can mix any stuff and image inputs in the same pipe:

```toml
[pipe.analyze_document_with_context]
type = "PipeLLM"
description = "Analyze a document page with additional context"
inputs = { 
    context = "Text",
    document.page_view = "Image"
}
output = "DocumentAnalysis"
prompt = """
Given this context: $context

Analyze the document page shown in the image and explain how it relates to the provided context: $document.page_view
"""
```

## Working with Documents

`PipeLLM` supports including documents (PDFs, etc.) in prompts. Documents are passed to the LLM along with your text prompt, allowing the model to analyze their content.

### Basic Document Input

Documents must be declared in the `inputs` section of your pipe definition. The document will be automatically passed to the LLM along with your text prompt.

```toml
[pipe.summarize_document]
type = "PipeLLM"
description = "Summarize a document"
inputs = { document = "Document" }
output = "DocumentSummary"
prompt = """
Summarize the key points from this document:

@document
"""
```

!!! important "Document Variable Tagging"
    It is necessary to tag document variables with `@document` or `$document`, just like with regular objects. This works in both `prompt` and `system_prompt`.

**Flexible Document Inputs**

You can use any concept that refines `Document` as an input, and choose descriptive variable names that fit your use case:

```toml
[concept.FinancialReport]
description = "A financial report"
refines = "Document"

[pipe.analyze_report]
type = "PipeLLM"
description = "Analyze financial report"
inputs = { financial_report = "FinancialReport" }
output = "ReportAnalysis"
prompt = """
Analyze this financial report and extract the key metrics: $financial_report
"""
```

### Multiple Documents

You can include multiple documents in a single prompt by listing them in the inputs:

```toml
[pipe.compare_documents]
type = "PipeLLM"
description = "Compare two documents"
inputs = { first_doc = "Document", second_doc = "Document" }
output = "DocumentComparison"
prompt = """
Compare these two documents and describe their similarities and differences: $first_doc and $second_doc
"""
```

For a variable number of documents, use the list syntax:

```toml
[pipe.merge_documents]
type = "PipeLLM"
description = "Merge multiple documents"
inputs = { documents = "Document[]" }
output = "MergedContent"
prompt = """
Combine the information from all these documents into a single coherent summary: $documents
"""
```

### Documents Inside a Structured Input

A document held in a field of a structured input is sent the same way: write the dotted path to the field, at any depth, for a single document or a list of them.

```toml
[concept.Claim]
description = "An insurance claim"

[concept.Claim.structure]
summary = { type = "text", description = "What happened", required = true }
form = { type = "concept", concept_ref = "native.Document", description = "The signed claim form", required = true }
annexes = { type = "list", item_type = "concept", item_concept_ref = "native.Document", description = "The annexes" }

[pipe.review_claim]
type = "PipeLLM"
description = "Check a claim against its files"
inputs = { claim = "Claim" }
output = "Text"
prompt = """
Does the claim "$claim.summary" agree with its form, $claim.form?

{% if claim.annexes %}
Its annexes: $claim.annexes
{% endif %}
"""
```

A document field is sent where the prompt prints the field itself. These reads print something else, so they send nothing:

- a field of the document, such as `$claim.form.title`, which is text;
- a check that the field is there (`{% if claim.annexes %}`), a comparison or a count (`{{ claim.annexes|length }}`);
- a filter that makes another value of the field, such as `{{ claim.annexes|map(attribute="title")|join(", ") }}`, or one item taken out of a list (`{{ claim.annexes[0] }}`);
- a loop over a list field, whose body reads texts of each document: `{% for annex in claim.annexes %}{{ annex.title }}: {{ annex.url }}{% endfor %}` lists the annexes, while `$claim.annexes` sends every one of them.

A field that holds no document sends nothing either, so guard an optional field with an `{% if %}` as above to leave the words around it out. Outside a [loop](#files-printed-in-a-loop), the template's other conditions do not decide what is sent: a document field printed under one, as in `{% if claim.summary %}$claim.form{% endif %}`, is sent whatever the condition gives, as a `Document` input is.

**The sources of a search are printed, never sent.** The `sources` of a `SearchResult` cite the web pages a [`PipeSearch`](PipeSearch.md) found, and no model reads a web page as a file, so `$search.sources` writes them as text. This holds for a `SearchResult` held in a field of a structure (`$report.search.sources`) and for a concept refining it. Loop over the sources to choose how each is written: `{% for source in search.sources %}{{ source.title }}: {{ source.url }}{% endfor %}`.

### Files printed in a loop

A prompt can take files from the items of a list, by looping over it and printing the file:

```toml
[pipe.compare_claims]
type = "PipeLLM"
description = "Compare several claims, each with its files"
inputs = { claims = "Claim[]" }
output = "Text"
prompt = """
Compare these claims.

{% for claim in claims %}
## {{ claim.summary }}
Form: {{ claim.form }}
{% for annex in claim.annexes %}
- Annex: {{ annex }}
{% endfor %}
{% endfor %}
"""
```

Each file is sent, and its number is printed where the loop prints it, so the model knows which claim it belongs to. Images follow the same rule, and `$claim.form`, `@claim.form` and `{{ claim.form }}` all work in the loop.

**Only the files the loop prints are sent.** A loop that keeps some items (`{% for claim in claims if claim.is_open %}`), or prints a file under a condition, sends those files alone, and they are numbered in the order they are printed, after the files the prompt reads directly. A file printed twice is sent once, under one number. A document the loop skips cannot fail the step either: when it is damaged, has no address or cannot be converted to PDF, the step fails only if the prompt prints it. Formatting or capturing a file counts as printing it, whatever is done with the result: `{% if claim.form|format %}`, `{% set note %}{{ claim.form }}{% endset %}`. Test the field itself, `{% if claim.form %}`, and print it where it belongs.

**Loop over the input or the field itself.** Pipelex works out which files a prompt reads when the method loads, by following the loop to its list. It does not follow a loop over something made from the list, such as `claims|sort(attribute="summary")`, `claims[:3]` or a name given by `{% set %}`, nor over a list with a fallback, `claim.annexes or []` or `claim.annexes|default([])`, nor an item picked by its position, `claims[0].form`: the file is then written as text and is not sent. Filter with the `if` of the loop instead, and put a loop over a list that may be absent inside a condition: `{% if claim.annexes %}{% for annex in claim.annexes %}{{ annex }}{% endfor %}{% endif %}`. When another loop of the same prompt does read that field, `{{ claims[0].form }}` prints the number of the file and sends it, as printing it in the loop would. To give each item a model call of its own, use a [`PipeBatch`](../pipe-controllers/PipeBatch.md).

### Lists with missing items

An input declared `Image?[]` or `Document?[]` is a list [whose items may be missing](../understanding-optionality.md#reading-a-list-whose-items-may-be-missing), such as the output of a batch in which one item failed. `$photos` sends the files that exist and prints, in the place of each missing one, why it is missing: `[Image 1], The model refused to produce this content., [Image 2]`. Declare the input `Image[]` when the prompt has nothing to say of the missing ones. To print the files one by one, loop over them: `{% for photo in photos %}{{ loop.index }}: {{ photo }} {% endfor %}`. The filter `join` reads the items as texts, so it prints the address of each file rather than its number, and so does any filter that works on text, or `~`, applied to one file of the loop: write the words beside `{{ photo }}` instead.

### Combining Text, Images, and Documents

You can mix text, image, and document inputs in the same pipe:

```toml
[pipe.analyze_with_context]
type = "PipeLLM"
description = "Analyze a document with context"
inputs = {
    context = "Text",
    screenshot = "Image",
    reference_doc = "Document"
}
output = "ContextualAnalysis"
prompt = """
Given this context: $context

And this screenshot for reference: $screenshot

Analyze the document and explain how it relates to the context: $reference_doc
"""
```

## Files Held by a Dynamic Input

An input declared `Dynamic` says nothing of the kind of value it will hold, so a prompt renders it as text, as it renders any input that is no file. **A file is the exception: when a `Dynamic` input turns out, at run time, to hold an image or a document, a prompt that prints it is refused**, and the step fails before any model is called. An image or a document reaches a model as a file only when its input is declared as one, so the prompt would otherwise carry the file's URL, and the model would answer about that URL without ever seeing the file.

The step fails with the code `method.input_concept_mismatch`, and the message names the input and what to declare it as:

```text
The input 'evidence' is declared `Dynamic` and holds an image in this run, which the prompt would write as text instead of sending it to the model as a file: declare 'evidence' as `Image`, or as a concept refining `Image`.
```

What to do depends on what the input holds:

| The `Dynamic` input holds | What sends the file |
| --- | --- |
| an image or a document | declare the input `Image` or `Document`, or a concept refining one |
| a list of images, or a list of documents | declare it `Image[]` or `Document[]`, or a list of a concept refining one |
| a list mixing files with other values | give the files an input of their own, declared `Image[]` or `Document[]` |
| a structure whose field holds the file, or a list of files | declare it as the concept of that structure, and print the field itself (`$claim.form`) |
| a list of structures, each holding a file | declare it as a list of the concept of that structure, and [print the field in a loop](#files-printed-in-a-loop) |

Only a prompt that prints the file is refused. These reads work whatever the input holds:

- a check that the input is there (`{% if evidence %}`) or a count (`{{ evidence|length }}`);
- a text field of the file, such as `$evidence.caption` or `{{ evidence.url }}`;
- a file printed in a branch of the template that the run does not take;
- a structure printed whole (`@claim`), which is written as text whatever its input is declared as, and the `sources` of a `SearchResult`, which cite web pages.

A template that turns the value into another text itself, with a filter such as `{{ evidence|join(", ") }}` or `{{ evidence|trim }}`, or with `~`, is not checked: it writes the file's URL. The `format` and `tag` filters, which `$evidence` and `@evidence` stand for, are checked wherever they are written, a condition included.

`| with_images` on a `Dynamic` variable is refused when the method loads, since nothing says the value holds images.

The same rule governs the prompt and the negative prompt of a [`PipeImgGen`](PipeImgGen.md), and the prompt and the questions of a [`PipeJudge`](PipeJudge.md). A [`PipeCompose`](PipeCompose.md) template writes text and calls no model, so it renders whatever a `Dynamic` input holds.

## Configuration

`PipeLLM` is configured in your pipeline's `.mthds` file.

### MTHDS Parameters

| Parameter                   | Type                | Description                                                                                                                                                                  | Required |
| --------------------------- | ------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------- |
| `type`                      | string              | The type of the pipe: `PipeLLM`                                                                          | Yes      |
| `description`               | string              | A description of the LLM operation.                                                                           | Yes      |
| `inputs`                    | dictionary          | The input concept(s) for the LLM operation, as a dictionary mapping input names to concept codes. An input name is a plain `snake_case` name; for an image within structured content, declare the structured value (e.g., `page = "Page"`) and read the field through it in the prompt (`@page.page_view`). | No       |
| `output`                    | string              | The output concept produced by the LLM operation with multiplicity notation using brackets (e.g., `"Text"`, `"Text[]"`, `"Text[3]"`).                                                | Yes      |
| `model`                       | string or table     | Specifies the LLM choice by name, setting, or preset to use.              | No       |
| `model_to_structure`                       | string or table     | LLM choice used whenever this `PipeLLM` produces a structured output. Applies both to direct structured generation and to the structuring step when `structuring_method = "preliminary_text"` is set. | No       |
| `system_prompt`             | string              | A system-level prompt to guide the LLM's behavior (e.g., "You are a helpful assistant"). Supports the same variable syntax as `prompt`, including image and document references.  | No       |
| `prompt`           | string              | A template for the user prompt. Use `$` for inline variables (e.g., `$topic`). Use `@input_name` as a block sigil on its own line to insert the content of an entire input — inline `@var` raises `TemplateSigilSyntaxError` when `var` collides with a declared input. For a declared-optional input (`?`), use `@?input_name` — it inserts the content when present and renders nothing when absent, and counts as a guard for the optionality lint (a bare `$var`/`@var` reference to an optional input is rejected as `optional_input_unguarded`; see [Understanding Optionality](../understanding-optionality.md)). Image and document variables follow the same rules. Escape with `@@` or `$$` to emit a literal `@` or `$` (e.g., `@@font-face` inside a `<style>` block). | No       |
| `structuring_method`        | string              | `"direct"` (default) generates the structured output in one LLM call. `"preliminary_text"` expands the pipe at load time into a `PipeLLM` (text) + [`PipeStructure`](./PipeStructure.md) sequence — two LLM calls. Cannot be combined with a `Text` output. | No       |
| `templating_style`          | string or table     | How this pipe's inputs are tagged into the prompt. A bare string is the tag style (`"xml"`, `"ticks"`, `"square_brackets"`, `"no_tag"`); a table sets both, `{ tag_style = "xml", text_format = "markdown" }`. Omit it to use the runtime default. See [Templating Style](../../templating-style.md). | No       |

### LLM Setting Fields

When `model` is specified as a table (inline LLM setting), it accepts the following fields:

| Field | Type | Description |
|-------|------|-------------|
| `model` | string | Model name or alias (e.g., `"claude-4.5-sonnet"`, `"@default-premium"`) |
| `temperature` | float | Sampling temperature (0.0 – 1.0) |
| `max_tokens` | integer | Maximum output tokens |
| `reasoning_effort` | string | Reasoning depth: `"none"`, `"minimal"`, `"low"`, `"medium"`, `"high"`, `"xhigh"`, `"max"`. Applies to structured outputs too, generated with this setting when no `model_to_structure` is named. |
| `reasoning_budget` | integer | Explicit token budget for reasoning. Mutually exclusive with `reasoning_effort`. Supported by Anthropic and Google only. |
| `description` | string | Human-readable description (for presets) |

A setting the model it resolves to cannot take is refused when the method loads, before a run spends anything: validation runs the check the model's worker runs before every call, so a reasoning setting on a model that does not reason, a reasoning budget on a model taking only an effort, or a budget its `max_tokens` cannot hold is an `llm_setting_refused_by_model` error on the `model` or `model_to_structure` field holding the setting. The setting checked is the one the output is generated with: `model` for a single text, the structuring setting for anything else.

A text the model cannot finish within `max_tokens`, or within its context window, fails the pipe with `LLMCompletionTruncatedError` rather than passing the partial text on as the pipe's output, and a text the model refuses or a safety filter stops fails it with `LLMCompletionRefusedError`. A structured output fails the same way, on every provider, and the error names it as a structured output: it fails at once, without asking the model again, even when what the model had written satisfies the concept's structure. The first error names the output tokens used and the limit sent, so raising `max_tokens` or shortening the input is the fix; a model that reasons spends its reasoning from the same limit. On an Anthropic model, a structured output's `max_tokens` is held to what the structured-output timeout allows, so when that lowered limit cut it the error says so and its fix is a lower reasoning effort or a smaller output, never a higher `max_tokens`. A request the provider refuses outright because the prompt plus the output it requests with `max_tokens` exceed the model's context window fails with the code `model.context_exceeded`: shortening the input or lowering `max_tokens`, which may be the model's default when the pipe sets none, or choosing a model with a larger context window, fixes it.

A `prompt` or `system_prompt` that names a filter or a test Jinja2 does not know inside a conditional block loads, because Jinja2 resolves such a name only when the block renders. The run then fails at the pipe, before any model is called, with the code `method.template_invalid`: the message names the field and the unknown name, quotes none of the prompt, and comes with a next step, and a hosted run answers it with HTTP 422.

!!! tip "More on Reasoning"
    For provider-specific behavior and model-specific examples, see [Reasoning Controls](../../../under-the-hood/reasoning-controls.md).

### Output Multiplicity

Specify output multiplicity using bracket notation in the `output` field:

- **Single output** (default): `output = "Text"` - generates exactly one item
- **Variable output**: `output = "Text[]"` - lets the LLM decide how many items to generate
- **Fixed output**: `output = "Text[5]"` - generates exactly 5 items

Examples:

```toml
# Single output (default)
output = "Summary"

# Variable - extract all keywords found
output = "Keyword[]"

# Fixed - generate exactly 3 alternatives
output = "Headline[3]"
```

!!! info "Learn More About Multiplicity"
    For a comprehensive guide on output multiplicity, input multiplicity, and the philosophy behind how Pipelex handles single items versus collections, see [Understanding Multiplicity](../understanding-multiplicity.md).

## Structuring Method (preliminary_text) { #structuring-method-preliminary-text }

By default, `PipeLLM` asks the LLM to produce the target structured output in a single call. For some tasks — especially complex extractions from images or documents where the model thinks better in prose than in JSON — you can opt into a two-stage approach:

```toml
[pipe.review_restaurant]
type = "PipeLLM"
description = "Write a structured review of a restaurant from a transcript"
inputs = { transcript = "Text" }
output = "RestaurantReview"
structuring_method = "preliminary_text"
prompt = """
Write a thorough review of this restaurant based on the transcript:

@transcript
"""
```

### What happens at load time

When Pipelex parses a `.mthds` file with `structuring_method = "preliminary_text"`, it rewrites the pipe **before any execution** into a [`PipeSequence`](../pipe-controllers/PipeSequence.md):

1. **Step 1 — `<pipe_code>__draft_text`**: a `PipeLLM` that inherits your original `inputs`, `system_prompt`, `prompt`, and `model`. Its output is always a single `Text`. This is the "write the prose" call.
2. **Step 2 — `<pipe_code>__structure`**: a [`PipeStructure`](./PipeStructure.md) that takes the draft text and produces your declared output (preserving multiplicity — `Foo`, `Foo[]`, or `Foo[N]`). It uses `model_to_structure` if set, otherwise the default LLM choice for object generation.

The wrapping `PipeSequence` keeps your original `pipe_code`, so anything that calls or references your pipe (other pipes, `main_pipe`, the run API) keeps working unchanged.

### Trade-offs

- **Two LLM calls per invocation** instead of one — slower and more expensive.
- **Better quality on complex schemas**, especially with vision models: the prose stage isn't constrained by the JSON schema, then a focused structuring call extracts the typed result.
- **Independent model choice for the structuring step** via `model_to_structure` — pair an expensive vision model for step 1 with a cheap fast model for step 2.
- **Output cannot be `Text`** — there's nothing to structure. Pipelex rejects this at load time.

### When to choose what

- **Stick with `direct`** for most structured outputs — modern models handle them well and one call is always cheaper.
- **Switch to `preliminary_text`** when you're extracting from images or PDFs and a single-call structured output keeps missing fields, or when your schema is deep and the model produces better content in prose first.
- **Use [`PipeStructure`](./PipeStructure.md) directly** when the text already exists (extracted, searched, generated upstream).

## Examples

### Simple Text Generation Example

This pipe takes no input and writes a poem.

```toml
[pipe.write_poem]
type = "PipeLLM"
description = "Write a short poem"
output = "Text"
model = "$writing-creative"
prompt = """
Write a four-line poem about pipes.
"""
```

### Text-to-Text Example

This pipe summarizes an input text, using a `prompt` to inject the input.

```toml
[pipe.summarize_text]
type = "PipeLLM"
description = "Summarize a text"
inputs = { text = "TextToSummarize" }
output = "TextSummary"
prompt = """
Please provide a concise summary of the following text:

@text

The summary should be no longer than 3 sentences.
"""
```

### Vision (VLM) Example

This pipe takes an image of a table and uses a VLM to extract the content as an HTML table.

```toml
[pipe.extract_table_from_image]
type = "PipeLLM"
description = "Extract table data from an image"
inputs = { image = "TableScreenshot" }
output = "TableData"
prompt = """
Extract the table data from this image and format it as a structured table: $image
"""
```

### Structured Data Extraction Example

This pipe extracts a list of `Expense` items from a block of text.

```toml
[concept.Expense]
structure = "Expense" # Assumes a Pydantic model 'Expense' is defined

[pipe.process_expense_report]
type = "PipeLLM"
description = "Process an expense report"
inputs = { report = "ExpenseReport" }
output = "ProcessedExpenseReport"
prompt = """
Analyze this expense report and extract the following information:
- Total amount
- Date
- Vendor
- Category
- Line items

@report
"""
```

In this example, `Pipelex` will instruct the LLM to return a list of objects that conform to the `Expense` structure.

### Reasoning Example

This pipe uses extended reasoning to analyze a complex topic in depth:

```toml
[pipe.deep_analysis]
type = "PipeLLM"
description = "Analyze a complex topic with extended reasoning"
inputs = { topic = "Text" }
output = "Analysis"
model = { model = "claude-4.5-sonnet", temperature = 0.1, reasoning_effort = "high" }
prompt = """
Analyze the following topic in depth, considering multiple perspectives:

@topic
"""
```

You can also reference a reasoning preset:

```toml
[pipe.deep_analysis]
type = "PipeLLM"
description = "Analyze a complex topic with extended reasoning"
inputs = { topic = "Text" }
output = "Analysis"
model = "$deep-analysis"
prompt = """
Analyze the following topic in depth, considering multiple perspectives:

@topic
"""
```

## Related Documentation

- [The MTHDS Language Tutorial](../../../get-started/mthds-language-tutorial.md#step-1-hello-world) - Starts from a single PipeLLM and builds a method step by step
- [Invoice extraction](https://github.com/Pipelex/methods/tree/main/methods/invoice_extraction) - A method in the method library that extracts structured invoice data using both the OCR text and the page view
- [Tweet optimizer](https://github.com/Pipelex/methods/tree/main/methods/tweet_optimizer) - A method in the method library that scores a draft tweet and rewrites it in your style
- [Table extraction](https://github.com/Pipelex/methods/tree/main/methods/table_extraction) - A method in the method library that extracts a table from a screenshot into HTML, then reviews it against the image
- [Gantt chart extraction](https://github.com/Pipelex/pipelex-cookbook/tree/main/methods/extract_gantt) - A cookbook method that returns every task and milestone of a Gantt chart image with their dates