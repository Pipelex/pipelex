---
description: "Multiplicity defines whether a pipe handles single items or collections. Build flexible Methods that scale from one document to thousands."
---

# Understanding Multiplicity

!!! tip "MTHDS Standard Reference"
    Multiplicity is part of the MTHDS open standard. For the authoritative language specification, see [Multiplicity](https://mthds.ai/latest/language/multiplicity/) on mthds.ai. This page documents Pipelex-specific behavior and usage.

Multiplicity in Pipelex defines how many items a particular stuff can comprise in a particular context. This applies to any of the pipe input variables and also to the output of the pipe. This idea is fundamental to building flexible AI methods that can handle both single items and collections.

This guide explains the philosophy behind multiplicity in Pipelex and how to use it effectively in your pipelines.

## The Philosophy: Why Concepts Are Always Singular

In Pipelex, concepts are always defined in the singular form. You define a `Keyword`, not `Keywords`. You define an `Invoice`, not `Invoices`. This isn't just a naming convention—it's a fundamental design principle.

### Concepts Represent Semantic Entities

A concept represents a semantic entity—a meaningful piece of knowledge with clear boundaries. When you define a concept, you're describing what something *is*, not how many of them you might have:

```toml
[concept]
Keyword = "A significant word or term extracted from text"
ProductIdea = "A concept for a new product or service"
SourceDocument = "A written or printed record containing information"
```

Each of these definitions describes a single, coherent entity. The essence of what makes something a "Keyword" doesn't change whether you have one keyword or a hundred.

### Lists Are Circumstantial, Not Essential

The number of items you're working with is a circumstantial detail of your method, not part of the concept's identity:

- A pipe that extracts keywords from text might find 3 keywords or 30—but each is still a `Keyword`
- A pipe that generates product ideas might produce 5 ideas or 10—but each remains a `ProductIdea`
- A pipe that processes documents might handle 1 document or a batch of 100—but each is still a `SourceDocument`

By keeping concepts singular and using multiplicity to express quantity, Pipelex maintains a clean semantic model that's both flexible and intuitive.

## Output Multiplicity

Output multiplicity controls how many items a pipe produces. You can specify this using bracket notation in the `output` field.

### The Three Output Multiplicity Modes

**1. Single output (default)**

When no brackets are used in the output, the pipe produces a single item:

```toml
[concept]
Summary = "A concise overview of content"

[pipe.summarize]
type = "PipeLLM"
description = "Create a summary of the document"
inputs = { document = "Text" }
output = "Summary"
prompt = """
Summarize this document concisely:

@document
"""
```

This is the default behavior and represents the most common case.

**2. Variable output (bracket notation `[]`)**

Use empty brackets in the output to let the LLM decide how many items to generate:

```toml
[concept.LineItem]
description = "A single line item from an invoice"

[concept.LineItem.structure]
description = "Description of the item or service"
quantity = { type = "number", description = "Quantity purchased" }
unit_price = { type = "number", description = "Price per unit" }
total = { type = "number", description = "Total price for this line" }

[pipe.extract_line_items]
type = "PipeLLM"
description = "Extract all line items from an invoice"
inputs = { invoice_text = "Text" }
output = "LineItem[]"
prompt = """
Extract all line items from this invoice:

@invoice_text

For each line item, extract the description, quantity, unit price, and total amount.
"""
```

The pipe will extract however many line items appear in the invoice. A simple invoice might have 2 line items, while a detailed purchase order might have 50.

**Common use cases for variable output:**

- Extract entities from text (unknown count in advance)
- Generate as many alternatives as needed
- List all items that match criteria
- Identify all occurrences of a pattern

A list whose items may be missing, each keeping its place and the reason why, is declared `LineItem?[]`: see [Lists whose items may be missing](understanding-optionality.md#lists-whose-items-may-be-missing).

**3. Fixed output (bracket notation `[N]`)**

Use a number in brackets to generate an exact number of items (a real list starts at `[2]` — see the note on `[1]` under the input side):

```toml
[concept]
Headline = "A catchy title for content"

[pipe.generate_headline_options]
type = "PipeLLM"
description = "Generate headline alternatives"
inputs = { article_text = "Text" }
output = "Headline[5]"
prompt = """
Read this article:

@article_text

Generate 5 different headline options for this article.
Make each one unique and compelling.
"""
```

The pipe will always produce exactly 5 headlines.

**Common use cases for fixed output:**

- Generate N alternative versions for A/B testing
- Create a fixed set of options for user selection
- Produce a specific number of variations for comparison
- Match external requirements (e.g., "always provide 3 recommendations")

### One value where a list is declared

A `PipeCondition` or a `PipeSequence` that declares its output as an open list, such as `Page[]`, also accepts a pipe giving one `Page`. Its result is then a real list of one page:

```toml
[pipe.select_pages]
type                = "PipeCondition"
description         = "Select the pages of a contract to read"
inputs              = { contract = "Document", cover_page = "Page", scope = "Text" }
output              = "Page[]"
expression_template = "{{ scope }}"
default_outcome     = "fail"

[pipe.select_pages.outcomes]
whole = "extract_pages"
cover = "keep_cover_page"

[pipe.extract_pages]
type        = "PipeExtract"
description = "Extract every page of the contract"
inputs      = { contract = "Document" }
output      = "Page[]"

[pipe.keep_cover_page]
type        = "PipeSequence"
description = "Keep the cover page alone"
inputs      = { cover_page = "Page" }
output      = "Page"
steps = [
  { from = "cover_page", result = "kept_page" },
]
```

When `scope` is `whole`, the condition gives every page `extract_pages` returns. When it is `cover`, it gives a list holding the one page `keep_cover_page` gives. Whatever reads the result finds a list either way: the output of the run, a later step, a batch, a loop in a template or the code of a `PipeFunc`. A sequence follows the same rule with its last step, a pipe or a [binding step](pipe-controllers/PipeSequence.md#binding-steps), and that last step still stores its own single value under its own `result`.

A controller that oversteps one of these limits is refused when the method loads, with `inadequate_output_multiplicity`:

- **Only an open list takes one value.** A controller declaring `Page[3]` needs a list of three.
- **A list never becomes one value.** A sequence declaring `Page` refuses a last step that gives `Page[]`.
- **One `Anything` or `Dynamic` does not fulfil a list**, since the value it stands for may be a list already.
- **A value that may be absent does not fulfil a list.** A pipe giving `Page?`, or one that may be skipped, may produce nothing, which is not the same as producing an empty list. Nor does one value asked of a condition or a sequence declaring a list, when the pipe giving it there may be skipped (see [Asking a pipe for another count](#asking-a-pipe-for-another-count)).

The rule follows what the pipes declare, with a step's `nb_output` or `multiple_output` counted in, and never the value they return. A step asking for several items gives a list, which is not put inside another one, and a step asking for a single one, with `nb_output = 1` or `multiple_output = false`, gives one value (see [Asking a pipe for another count](#asking-a-pipe-for-another-count)). A pipe that declares one value and returns a list, as a `PipeFunc` can, breaks its declaration, and the run fails with `pipe.output_multiplicity`, naming that pipe.

!!! note "What a pipe reads is not covered"

    The rule holds for the output a condition or a sequence declares, and nowhere else. A step reading `Page[]` where one `Page` is stored, or a `batch_over` naming one value, is still refused. To hand one value to a pipe that reads a list, first run a sequence of one step declaring the list, such as a sequence declaring `Page[]` whose step is `{ from = "page", result = "kept_page" }`.

### Asking a pipe for another count

A step of a controller can ask its pipe for another multiplicity than the one the pipe declares: `nb_output = 3` asks for three outputs, `multiple_output = true` for a list of any length, and `nb_output = 1` or `multiple_output = false` for a single value. An `nb_output` below 1 is refused, as `Text[0]` is. What reads the step's result is checked against what the step asks for, so a step with `nb_output = 3` on a pipe declaring `Text` stores a `Text[3]`.

Not every pipe can honour such a request. A `PipeLLM` gives what it is asked for, and a `PipeImgGen` the number of images it is asked for, while a `PipeFunc`, a `PipeCompose`, a `PipeExtract` or a `PipeSearch` gives the same thing whatever the step asks. **A pipe that gives one value where several are asked for, or a list where one value is asked for, fails the run** with `pipe.output_multiplicity`, naming the pipe. Validation finds it too, since a dry run makes the same comparison. Remove `nb_output` or `multiple_output` from the step, or have the result given by a pipe that honours it.

- **Through a condition or a sequence.** A `PipeCondition` passes the request on to the outcome it runs, and a `PipeSequence` to its last step, unless that step has an `nb_output` or a `multiple_output` of its own. One request is not passed on: `multiple_output = true` asks nothing new of a condition or a sequence that declares an open list, such as `Text[]`, which then gives the list it gives when it is asked for nothing. Its result is still compared with the request: an outcome or a last step whose pipe declares a list and returns one value, as a `PipeFunc` can, fails the run. The other steps of the sequence, and the branches of a `PipeParallel`, keep their own multiplicity.
- **A count is not fulfilled by a list of one.** A condition or a sequence declaring `Text[]` makes [a list of one value](#one-value-where-a-list-is-declared) when it is asked for nothing, and so when it is asked for a list with `multiple_output = true`. Asked for `nb_output = 3`, it fails the run when it is given one value, since the next step expects three.
- **One value asked of a list may be absent.** A pipe giving `Text[]` gives an empty list when it is skipped, but nothing when it is asked for a single value. So a step or a parallel's branch with `nb_output = 1` or `multiple_output = false` on a condition or a sequence declaring `Text[]`, or on a condition declaring one `Anything` over an outcome giving `Text[]`, may store nothing, when the pipe its request reaches reads plainly a value that may be absent. Validation looks inside the called condition or sequence, starting from what the calling sequence or parallel may lack, and treats the result as a value that may be absent: a sequence declaring `Text[]` or `Text` over it is refused, and so is a parallel whose combined output has a required field for it. See [Controllers Under Absence](understanding-optionality.md#controllers-under-absence) for the case where validation refuses a value that would always be there. Remove the request to keep the empty list, require the input in the calling sequence, take it as `Text?` in the pipe that reads it, or declare the sequence's output `Text?`.
- **The number of items is not compared.** A model may give fewer or more items than it is asked for, and the run goes on with the list it gave.
- **Nothing is compared** when the pipe was skipped and gave nothing, or when it declares one `Anything` or `Dynamic` and is asked for a single value, since that one value may be a list. Below a `PipeCondition` declaring one `Anything` or `Dynamic` and asked for a single value, the conditions and the sequences its outcomes run compare nothing either. They still pass the request on, so a `PipeLLM` gives one value, and a step among them with an `nb_output` or a `multiple_output` of its own is compared with it as usual. A [pipe signature](signature-pipes.md) is assumed to honour the request, and its mock output is what the step asks for.

## Input Multiplicity

Input multiplicity specifies whether a pipe expects a single item or multiple items as input. This allows you to design pipes that explicitly require lists or explicitly require single items.

### Syntax for Input Multiplicity

Input multiplicity is specified using bracket notation in the `inputs` dictionary:

```toml
# Standard syntax (single item, the default)
inputs = { document = "Text" }

# Variable list (indeterminate number of items)
inputs = { documents = "Text[]" }

# Fixed count (exactly N items)
inputs = { comparison_items = "Text[2]" }
```

### The Three Input Multiplicity Modes

**1. Single item (default)**

When you use the standard syntax, the pipe expects exactly one item. This is the default behavior:

```toml
[concept]
Report = "A detailed analytical document"

[pipe.analyze_report]
type = "PipeLLM"
description = "Analyze a single report"
inputs = { report = "Report" }
output = "Analysis"
prompt = """
Analyze this report in detail:

@report
"""
```

!!! note "Default Single Item Behavior"
    When no brackets are used, the input expects a single item. Only use brackets when you need multiple items (`[]`) or a specific count (`[N]`).

**2. Variable list (bracket notation `[]`)**

Use empty brackets `[]` to specify that the pipe expects a list with an indeterminate number of items:

```toml
[concept]
SourceDocument = "A written or printed record"
Summary = "A concise overview of multiple documents"

[pipe.summarize_all_documents]
type = "PipeLLM"
description = "Create a unified summary of multiple documents"
inputs = { documents = "SourceDocument[]" }
output = "Summary"
prompt = """
Analyze all of these documents:

@documents

Create a single unified summary that captures the key points across all documents.
"""
```

!!! info "Declare the list a pipe reads"
    A pipe that reads several items declares its input with `[]`, or `[N]` for a fixed count, even when it processes them all together in one prompt. Inside a `PipeSequence`, validation checks every step against what the steps before it stored (see [What each step reads](pipe-controllers/PipeSequence.md#what-each-step-reads)): a step whose pipe reads a single `Page` where an extraction stored `Page[]` is refused with `input_stuff_spec_mismatch`, and so is a step reading a list where a single value was stored, which [a sequence of one step](#one-value-where-a-list-is-declared) turns into a list.

    The list notation is also what lets you:

    1. **Batch over the items**: `batch_over` in a `PipeSequence` runs a pipe once per item of a list
    2. **Loop in templates**: iterate over the items using Jinja2 syntax (`{% for item in items %}`) in `PipeLLM`, `PipeCompose`, or `PipeCondition` prompts

**3. Fixed count (bracket notation `[N]`)**

Use a number in brackets `[N]` to specify that the pipe expects exactly that many items:

```toml
[concept]
Comparison = "A detailed comparison analysis"

[pipe.compare_two_images]
type = "PipeLLM"
description = "Compare exactly two images side by side"
inputs = { images = "Image[2]" }
output = "Comparison"
prompt = """
Compare these two images in detail:

@images

Describe their similarities, differences, and relative strengths.
"""
```

!!! note "A count of one is not a list"

    `Concept[1]` declares a **single** instance, not a one-item list — it is the same slot as `Concept`, with the count written out. Writing the count never wraps the value in an array, so a fixed count only ever means a real list when it is 2 or more. Like any single value, it becomes a list of one item when the `PipeCondition` or the `PipeSequence` giving it declares an open list (see [One value where a list is declared](#one-value-where-a-list-is-declared)). This holds everywhere the count appears: on an input, on an output, in the validate report, and at run time, where a `[1]` input takes the value itself and refuses a list exactly as a bare declaration does. `Concept[0]` is invalid.

## Practical Use Cases

### Use Case 1: Batch Processing with Variable Input

Process an unknown number of invoices, extracting structured data from each:

```toml
[concept]
InvoiceImage = "An image of an invoice document"
InvoiceData = "Structured invoice information"

[pipe.extract_single_invoice]
type = "PipeLLM"
description = "Extract data from one invoice"
inputs = { invoice_image = "InvoiceImage" }
output = "InvoiceData"
prompt = """
Extract all fields from this invoice:

@invoice_image
"""

[pipe.process_invoice_batch]
type = "PipeSequence"
description = "Process multiple invoices"
inputs = { invoice_images = "InvoiceImage[]" }
output = "InvoiceData[]"
steps = [
    { pipe = "extract_single_invoice", batch_over = "invoice_images", batch_as = "invoice_image", result = "all_invoice_data" }
]
```

The batch hands `extract_single_invoice` one image per run, so that pipe declares `invoice_image` as a single value, and a pipe declaring it as a list, `InvoiceImage[]`, is refused when the method loads. The batch's result is always one flat list. When the batched pipe gives a list for each item, as a `PipeExtract` gives the pages of each document, the lists are joined into one, in the order of the batched list: batching `Document[]` over a pipe whose output is `Page[]` stores a `Page[]`, never a list of lists. To keep each item's results together, batch a sequence that does the whole work for one item (see [When the branch pipe gives a list](pipe-controllers/PipeBatch.md#when-the-branch-pipe-gives-a-list)).

When the list is held in a field of a bigger value, such as the scans of an `InvoiceBatch`, `batch_over` takes the dotted path, `batch_over = "invoice_batch.scans"`: the sequence binds the list at that path, then batches over it (see [Batching over a field](pipe-controllers/PipeSequence.md#batching-over-a-field)).

### Use Case 2: Generate Fixed Alternatives for Testing

Create exactly 3 subject line variations for A/B testing:

```toml
[concept]
EmailContent = "The body text of an email"
SubjectLine = "An email subject line"

[pipe.generate_subject_lines]
type = "PipeLLM"
description = "Generate 3 subject line options"
inputs = { email_body = "EmailContent" }
output = "SubjectLine[3]"
prompt = """
Email content:
@email_body

Generate $_nb_output compelling subject lines for this email.
Each should use a different persuasion technique.
"""
```

### Use Case 3: Comparative Analysis

Compare exactly two products side by side:

```toml
[concept]
ProductDescription = "A description of a product's features"
Comparison = "A comparative analysis of products"

[pipe.compare_products]
type = "PipeLLM"
description = "Compare two products"
inputs = { products = "ProductDescription[2]" }
output = "Comparison"
prompt = """
Compare these two products:

@products

Provide a balanced comparison of features, benefits, and potential drawbacks.
"""
```

### Use Case 4: Entity Extraction with Unknown Count

Extract all company names mentioned in a document:

```toml
[concept]
Article = "A news or information article"
CompanyName = "The name of a company or organization"

[pipe.extract_companies]
type = "PipeLLM"
description = "Extract all company names from an article"
inputs = { article = "Article" }
output = "CompanyName[]"
prompt = """
Read this article:

@article

Extract all company and organization names mentioned in the article.
Only include entities that are explicitly named.
"""
```

## Best Practices

### When to Use Variable Output (`[]`)

Use variable output multiplicity when:

- The number of outputs depends on the content being analyzed
- You're extracting or identifying items (entities, keywords, issues)
- The count isn't known until after processing
- You want the LLM to use its judgment about completeness

### When to Use Fixed Output (`[N]`)

Use fixed output multiplicity when:

- You need a specific number for downstream processes
- You're generating alternatives for comparison or selection
- External requirements dictate a fixed count
- You want consistent batch sizes for processing

The language sets no upper bound on `N`, but a runtime may: validating a method dry-runs it with one mock item per declared item, so a runtime can refuse to load a method declaring more items for one slot than it allows. Pipelex's maximum, and how to raise it, is described in [Library Configuration](../../configuration/config-technical/library-config.md#how-many-items-a-method-may-declare). It covers `Concept[N]` on inputs and outputs, a controller step's `nb_output`, and a run's own `output_multiplicity` alike, and a dependency package's pipes as well as the method's own. Variable lists, `Concept[]`, declare no count and are never refused by it. A dry run also builds at most a budget of mock items in all, `max_dry_run_mock_items`, so many fixed counts together, or a batch over a fixed list whose branches each build another, can be refused even when every count is within the maximum. A mock object counts one item for itself and one for every object nested in it, and more for an object with more than 20 fields, and the mock texts filled to a field's constraints, such as a long `min_length`, are held to a budget of characters of their own, `max_dry_run_mock_text_characters`.

### When to Use Variable Input (Empty Brackets `[]`)

Use variable input multiplicity when:

- The pipe should handle batches of unknown size
- You're aggregating or summarizing multiple items
- The method involves collecting items before processing
- You want maximum flexibility in how the pipe is called

### When to Use Fixed Input (Brackets with Number `[N]`)

Use fixed input multiplicity when:

- The operation inherently requires a specific count (e.g., comparison of 2 items)
- You want to enforce validation at the pipeline level
- The prompt logic depends on an exact number of inputs
- You're preventing misuse by requiring the right number of items

## How Multiplicity Interacts with ListContent

When a pipe produces multiple outputs, Pipelex automatically wraps them in a `ListContent` container. This container maintains the type information:

```python
from pipelex.pipeline.runner import PipelexMTHDSProtocol

# Execute a pipe with multiple outputs
runner = PipelexMTHDSProtocol()
response = await runner.execute(pipe_code="extract_line_items", inputs={"invoice_text": "Your invoice text here..."})
pipe_output = response.pipe_output

# Get the list of line items
line_items_list = pipe_output.main_stuff_as_items(item_type=LineItem)
# Result: [LineItem(...), LineItem(...), LineItem(...)]

# Or work with the ListContent directly
line_items_container = pipe_output.main_stuff_as_list(item_type=LineItem)
# Result: ListContent[LineItem] with additional metadata
```

Similarly, when providing multiple inputs, you can use lists:

```python
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.core.stuffs.text_content import TextContent

runner = PipelexMTHDSProtocol()
response = await runner.execute(
    pipe_code="summarize_all_documents",
    inputs={
        "documents": [
            TextContent(text="Document 1 content..."),
            TextContent(text="Document 2 content..."),
            TextContent(text="Document 3 content..."),
        ]
    },
)
pipe_output = response.pipe_output
```

## Summary

Multiplicity in Pipelex gives you precise control over how many items flow through your pipelines:

- **Concepts stay singular** to maintain clean semantics
- **Output multiplicity** (bracket notation in `output` field) controls generation
- **Input multiplicity** (bracket notation in `inputs` definition) enforces expectations
- **Variable multiplicity** (`[]`) for unknown counts
- **Fixed multiplicity** (`[N]`) for exact requirements

By understanding and using multiplicity effectively, you can build pipelines that handle both single items and collections with clarity and type safety.

## How Multiplicity Crosses the Wire

A validate report tells a consumer exactly what you declared. On both the input and the output side of [`pipe_io_contracts`](../../under-the-hood/pipe-io-contracts.md), `multiplicity` is three-valued — `single`, `variable`, or `fixed` — and a `fixed` slot carries its exact count in `item_count`. Input entries additionally carry a JSON Schema, where a fixed count is stamped as `minItems`/`maxItems` on the array wrap and a variable list carries no bounds; the output entry reports the concept and the count without a schema. `Concept[1]` is reported as `single`, with no list framing, exactly as it behaves at run time.

## Related Documentation

- [Understanding Optionality](understanding-optionality.md) — the other axis of a slot's shape
- [Intent Hints](../concepts/intent-hints.md) — how a hint on a plural slot applies per item

