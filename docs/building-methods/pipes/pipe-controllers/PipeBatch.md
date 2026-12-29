---
description: "PipeBatch maps a single pipe over a list of items in parallel. Process collections of documents or records efficiently in Pipelex pipelines."
---

# PipeBatch

The `PipeBatch` controller provides a powerful "map" operation for your pipelines. It takes a list of items as input and runs the same pipe on each item in the list, executing the branches concurrently for efficiency.

This is the ideal controller for processing collections of documents, images, or any other data records where the same logic needs to be applied to each one independently.

## How it works

`PipeBatch` orchestrates a parallel, per-item execution of a single "branch pipe".

1.  **Input List**: It identifies an input list from the working memory.
2.  **Branching**: For each item in the input list, it creates a new, isolated execution branch.
3.  **Isolation & Injection**: Each branch gets its own working memory, holding a copy of its item, under the `input_item_name`, and a copy of each value its branch pipe reads: the pipe's declared inputs, and what its own steps need when it is a controller. The rest of the batch's working memory, the batched list included, is not copied into the branch, so starting a batch costs its number of items plus the size of what a branch reads, never the two multiplied. Because every copy is the branch's own, a branch that rewrites its item or an input in place (a `PipeFunc` can) leaves the batched list, the batch's memory and every other branch as they were. A branch pipe reads only what it declares as inputs: a `PipeFunc` branch looking up a value its pipe does not declare does not find it.
4.  **Concurrent Execution**: The specified `branch_pipe_code` runs across the branches concurrently, by default at most `max_concurrency` branches at a time, the next branch starting as soon as a running one ends. Each branch pipe operates only on its own item.
5.  **Aggregation**: As each branch ends, `PipeBatch` keeps its output and drops the working memory the branch ran in, with the intermediate values its steps produced. After all branches have completed, it aggregates the outputs into a single new list, which becomes the final output of the `PipeBatch` pipe. An item that gives nothing [keeps its place](#when-an-item-gives-nothing) until the list is given as a plain one. When the branch pipe itself gives a list, the branches' lists are joined into that one list (see [When the branch pipe gives a list](#when-the-branch-pipe-gives-a-list)).

## Concurrency

`PipeBatch` does not spawn every branch at once. At most `max_concurrency` branches run at a time, a setting under `[interpreter.pipeline_execution]` (default `8`), and they run as a sliding window: the branches start in the order of the list, and the next one starts as soon as any running branch ends, so one slow item holds up only its own place and never the branches after it. A branch's working memory is made only when it starts, so at most `max_concurrency` branch memories exist at once. This keeps a large batch — one pipe over thousands of items — from overwhelming memory, the asyncio event loop, and provider rate limits.

To restore unbounded fan-out (every branch started at once), set `max_concurrency = "unbounded"`.

The setting is read **once, when the run's parameters are built**, and then frozen onto the run (`PipeRunParams.batch_max_concurrency`) — every `PipeBatch` in that run, at any depth, uses the value that was in effect when the run started. Editing the config while a run is in flight does not reshape it. This matters most on a durable-execution backend, where the bound also decides which branches start at each of the backend's task boundaries: a value re-read mid-run could make a replay start its branches in a different order from the recorded history.

Results always preserve input order regardless of the concurrency bound.

### When a branch fails

When a branch fails and its pipe does not [tolerate the failure](#going-on-when-an-item-fails), the batch starts no further branch. The branches already running are not cancelled: each runs to its end, so its steps finish cleanly and record their trace and their cost, rather than being cut off in the middle of a model call that is billed either way. Once every running branch has ended, the batch fails with the error of the failed branch that comes first in the list, whichever failed first in time. The branches that had not started never run, and the batch hands back no partial list.

So with a bounded window a failure costs at most the branches that were running beside it, `max_concurrency` minus one at the most, never the rest of the list. Under `max_concurrency = "unbounded"` every branch is already running when one fails, so every one of them runs to its end. On a durable backend, which branches had started when the failure came depends only on the order in which branches ended, which the run's history records, so a replay starts exactly the same branches.

For durable, rate-limited execution of very large batches, run the pipeline on the Temporal track. A live batch over more than 100 items run in process logs a warning saying so; a durable backend whose router runs the batch durably leaves that warning out.

## Very wide batches on a durable runtime

On a durable runtime, a run keeps a history of what it did, and its engine bounds that history in bytes and in events. Every item of a batch writes into its run's history what its branch starts with and what it hands back, so the number of items a batch can run depends on how large each item and its branch's inputs are, not on a fixed item count.

Before its first item starts, a `PipeBatch` asks the runtime's router whether the whole batch fits. A runtime that runs in one process keeps no such history and always answers yes. A durable runtime may estimate what the batch would write from its first item and its item count, and refuse a batch that would not fit, before any item is billed, rather than let its engine end the run halfway; a runtime that does not check lets the batch run. A refused batch fails at the `PipeBatch` with `input.too_large`, whose `input` is the batched list as you named it, whose `size` is its item count and whose `limit` is the largest item count that fits, left out when not even one item fits, and which carries no `unit`, since a count of items is none of the units the code takes; its message, for the operator, also names the bytes and the events the batch would write and those the run had left. When items later in the list turn out much larger than the first, the runtime may also stop the batch during its fan-out, with the same code and a message saying how many items had started.

To run a list that is refused, split it into shorter lists, each batched by a run of its own, or make each item, and what its branch pipe reads besides it, smaller. When not even one item fits, only smaller items help, and the refusal says so.

## When the branch pipe gives a list

A batch stores one list. When its branch pipe declares a single output, the batch holds one item per branch. When its branch pipe declares a list, the batch joins the lists its branches give into one, in the order of the batched list, so their lists are not kept as items; a pipe declaring one `Anything` is the exception described below.

| The branch pipe declares | The batch stores |
| ------------------------ | ---------------- |
| `Joke`, `Joke?` or `Joke??` | one slot per item, holding a joke or, [where the item gave nothing](#when-an-item-gives-nothing), a gap |
| `Page[]` | `Page[]`, the pages of every item, in order |
| `Text[3]` | `Text[]`, the texts of every item, in order |
| `Page?[]` | `Page?[]`, the pages and the gaps of every item, in order |

A branch that gives an empty list adds nothing, and a fixed count does not survive, since the length of the result depends on the batch. The run's graph still shows which branch each item came from: it links each branch's own result, its list included, to the batch's.

Whether the results are joined follows from the output the branch pipe **declares**, never from the value it returns, so the result is known before any run. A branch pipe declaring one `Anything` gives one item, also when the value it returns is a list. The one value of a concept whose Python class is itself a list, `structure = "Basket"` naming a `ListContent` subclass, is one item too.

A branch that returns something else than its pipe declares, one value for a list or a list for one value, fails the run with `pipe.output_multiplicity`, naming the branch pipe. Each result is checked as its branch ends, so no further item is run (see [When a branch fails](#when-a-branch-fails)). It happens with a `PipeFunc` returning something else than its annotation says, which only a live run finds, since a dry run never calls the function, and with a `PipeSearch` declared with a list, which gives one value of its output concept all the same, and which the dry run of `pipelex validate` finds. A `PipeCondition` whose outcomes do not fit the list or the single value it declares is refused earlier, when the method loads (see [PipeCondition](PipeCondition.md#output-multiplicity)). A condition or a sequence declaring a list gives one on every run, [one value having become a list of one item](../understanding-multiplicity.md#one-value-where-a-list-is-declared), so the batch joins it like any other.

The rule is the same for a batch written as a [sequence step's](PipeSequence.md) or a [parallel branch's](PipeParallel.md) `batch_over`.

### Keeping each item's results together

To work on each item's results as a group, batch a small `PipeSequence` that does the whole work for one item. Here each review needs all the pages of one article, so the sequence fetches the pages and reviews them before the batch gathers anything:

```toml
[pipe.review_articles]
type = "PipeBatch"
description = "Review each article"
inputs = { articles = "Document[]" }
output = "ArticleReview[]"
branch_pipe_code = "fetch_and_review"
input_list_name = "articles"
input_item_name = "article"

[pipe.fetch_and_review]
type = "PipeSequence"
description = "Fetch one article, then review its pages together"
inputs = { article = "Document" }
output = "ArticleReview"
steps = [
    { pipe = "fetch_article", result = "pages" },
    { pipe = "review_article", result = "review" },
]
```

Batching `fetch_article` and then `review_article` in two batches would not do: the first batch gives the pages of all the articles as one list, so the second would review one page at a time. You can also have the branch pipe return one value of a concept that holds the group.

## What is checked when the method loads

A batch hands its branch pipe one item per run and stores an open list, and a `PipeBatch` whose declaration says otherwise is refused before any run:

- **The batch item is one value.** A branch pipe declaring the input named by `input_item_name` as a list, `pages = "Page[]"` or `pages = "Page[3]"`, is refused with `input_stuff_spec_mismatch`, whatever its concept. Declare the item as one value, or batch a sequence that does the whole work for one item. This holds for a sequence step's and a parallel branch's `batch_over` too.
- **The input list is a list of what the branch pipe reads as its item.** An `input_list_name` whose input is declared as a single value, or as a list of another concept, is refused with `input_stuff_spec_mismatch`. A fixed count, `Parcel[3]`, is a list, and so is a list of a concept refining the item's. An item read as `Anything` takes any list, while an input declared `Anything[]` is not known to hold a narrower concept, as for a [sequence batching over its own input](PipeSequence.md#what-each-step-reads).
- **The output is an open list of the concept the branch pipe gives.** A single output, `Text`, or a fixed count, `Text[3]`, is refused with `inadequate_output_multiplicity`, and an open list of another concept with `inadequate_output_concept`. The output may be a concept the branch pipe's output refines, or `Anything[]`. `X?[]` is an open list like `X[]`.
- **The output is `X?[]` when items may have failed.** A batch over a pipe declared `??` that declares its output `X[]` is refused with `optional_not_handled` (see [Going on when an item fails](#going-on-when-an-item-fails)).

A `PipeBatch` is checked after the pipes it runs and before those that call it, so a sequence ending with a batch that wrongly declares one value is not told to declare one value too.

## When an item gives nothing

An item may end without a value: its pipe is a `PipeCondition` that chose `continue`, a value it reads is absent, or it failed and its output is declared `??`. When the branch pipe gives one value, the batch keeps the item's place in the list all the same. The slot holds a **gap**, which says why the item is missing, so the result has one slot per item, in the order of the batched list. [Lists whose items may be missing](../understanding-optionality.md#lists-whose-items-may-be-missing) says what a gap holds and how pipes read a list that has some.

What the batch declares decides what leaves it:

- **`output = "X[]"`** gives the items that exist. The gaps of skipped items are left out, and the failure of an item fails the batch.
- **`output = "X?[]"`** gives every slot, gaps included.

This is what makes "keep or skip" a one-liner: batch a condition that builds a result for the items that qualify and `continue`s past the rest, declare `X[]`, and the output is the list of the results kept.

### Going on when an item fails

Declare the branch pipe's output `??`, and the batch's `X?[]`:

```toml
[pipe.draw_all]
type = "PipeBatch"
description = "Draw one visual per section, keeping the place of any that could not be drawn"
inputs = { sections = "Section[]" }
output = "Image?[]"
branch_pipe_code = "draw_section"
input_list_name = "sections"
input_item_name = "section"

[pipe.draw_section]
type = "PipeImgGen"
description = "Draw one section"
inputs = { section = "Section" }
output = "Image??"
prompt = "An illustration of $section"
```

A refused image then leaves a gap holding the refusal, and the other images are made. A failure that `??` [does not tolerate](../understanding-optionality.md#tolerating-a-failure), such as a mistake in the method, still fails the batch.

A list that may hold failed items never leaves as a plain list without a word. Declared `X[]` over a branch pipe declared `??`, the batch is refused when the method loads, with `optional_not_handled`. A failure the declarations do not show, such as one tolerated by a step inside a branch pipe declared `X?`, fails at run time the pipe that gives the list as `X[]`, with that failure. When that pipe is the batch itself, no further item starts, as after any failure of an item. A pipe that only reads the list as `X[]` goes on with the items that exist, as it does with any gap.

Two rules bound what a batch goes through before it gives up:

- **When every item failed, the batch fails**, with the problem of the first failed item in the order of the list. It takes at least one item that failed, and no item that gave a value or ended with a gap of its own that no failure explains. An item skipped because of an absence that already existed before it ran, a gap of the batched list or an absent value every item reads, counts neither way.
- **When the credit runs out, no other item starts.** A failure with `pipelex.billing.credit_exhausted`, or with any code whose page says that it stops a batch, would meet every item left, so the batch starts none of them. The items already running finish. Each item never started leaves a gap of the kind `not_attempted`. The rule reads the failure's code alone, and it holds only when the branch pipe tolerates the failure, since the batch fails otherwise.

### Batching a list that has gaps

A batch over a list with gaps gives each gap to its branch pipe as an absent item. A plain input skips the pipe with no work done, and the slot holds a gap that chains to the first one. A `?` input runs it. So several batches in a row keep the same positions from the first list to the last.

### When the branch pipe gives a list

None of this applies to a branch pipe declared with a list, `Text[]`: the batch joins the lists, with the gaps they hold when it is declared `Text?[]`, and a skipped run adds nothing to the result, even when a tolerated failure is why it was skipped. To keep one slot per item, have the branch pipe give one value holding the group.

## Configuration

`PipeBatch` is configured in your pipeline's `.mthds` file.

### MTHDS Parameters

| Parameter          | Type         | Description                                                                                                                                      | Required |
| ------------------ | ------------ | ------------------------------------------------------------------------------------------------------------------------------------------------ | -------- |
| `type`             | string       | The type of the pipe: `PipeBatch`                                                                          | Yes      |
| `description`      | string       | A description of the batch operation.                                                                           | Yes      |
| `inputs`           | dictionary   | The input concept(s) for the batch operation, as a dictionary mapping input names to concept codes. The one named by `input_list_name` is a list of what the branch pipe reads as its item.                                                     | Yes       |
| `output`           | string       | What the batch operation produces: an open list, `X[]`, of the concept the branch pipe gives, or `X?[]` to keep the place of each item that gave nothing.                                                | Yes      |
| `branch_pipe_code` | string       | The name of the single pipe to execute for each item in the input list.                                                                          | Yes      |
| `input_list_name`  | string       | The name of the input list to iterate over. Must match one of the keys in `inputs`, so it is a plain input name, a `snake_case` identifier matching `[a-z][a-z0-9_]*`, and never a path into a field: a dotted name such as `catalog.pages` is refused as `invalid_input_name`. To map a pipe over a list held in a field, have the calling sequence bind it to the batch's list with a binding step, or run the branch pipe in a sequence step whose dotted `batch_over` binds the list and batches over it (see [Batching over a field](PipeSequence.md#batching-over-a-field)). Typically a plural noun (e.g. `articles`). | Yes      |
| `input_item_name`  | string       | The name that an individual item from the list will have inside its execution branch — this is how the branch pipe finds its input, which it declares as one value, never as a list. It is a [stored name](PipeSequence.md#stored-names), so a plain input name like `input_list_name`, a `snake_case` identifier matching `[a-z][a-z0-9_]*`: a name in any other form, such as `Article`, `issue.article` or `_bound_article`, is refused as `invalid_input_name`. Must differ from `input_list_name` and from every key in `inputs`. Typically the singular form of the list name (e.g. `article`). | Yes      |

### Example: Summarizing a list of articles

Suppose you have a list of articles and you want to generate a summary for each one.

```toml
# The pipe that knows how to summarize one article
[pipe.summarize_one_article]
type = "PipeLLM"
description = "Summarize a single article"
inputs = { article = "ArticleText" }
output = "ArticleSummary"
prompt = "Please provide a one-sentence summary of the following article:\n\n@article"

# The PipeBatch definition
[pipe.summarize_all_articles]
type = "PipeBatch"
description = "Summarize a batch of articles in parallel"
inputs = { articles = "ArticleText[]" }  # This is the list to iterate over
output = "ArticleSummary[]" # This will be the list of summaries
branch_pipe_code = "summarize_one_article"
input_list_name = "articles" # Name of the input list to iterate over
input_item_name = "article" # Name of an item within the branch
```

How this works:
1.  The `summarize_all_articles` pipe receives a list of `ArticleText` items under the name `articles`. Let's say it contains 10 articles.
2.  `PipeBatch` creates 10 parallel branches.
3.  In branch #1, it takes the first article from the `articles` list, puts it into the branch's isolated working memory, and gives it the name `article` (as specified by `input_item_name`).
4.  The `summarize_one_article` pipe is then executed in branch #1. It looks for an input named `article`, finds the injected article, and produces a summary.
5.  Steps 3 and 4 run concurrently across branches, up to `max_concurrency` at a time (8 by default): articles 1 to 8 start together, and article 9 starts as soon as any of them is summarized, until all 10 articles are processed.
6.  Once all `summarize_one_article` pipes are done, `PipeBatch` collects the 10 `ArticleSummary` outputs and bundles them into a single `ArticleSummary[]` list. This list is the final result.

## Related Documentation

- [Understanding Multiplicity](../understanding-multiplicity.md) - How Pipelex handles lists and batch processing
- [Understanding Optionality](../understanding-optionality.md) - Presence markers, absence records, and lists whose items may be missing
