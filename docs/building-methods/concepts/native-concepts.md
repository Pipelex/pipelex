---
description: "Pipelex ships with built-in native concepts for text, images, documents, and numbers. Use them as ready-made building blocks in any pipeline."
---

# Native Concepts

Pipelex includes several built-in native concepts that cover common data types in AI methods. These concepts come with predefined structures and are automatically available in all pipelines—no setup required.

For an introduction to concepts, see [Define Your Concepts](define_your_concepts.md).

## What Are Native Concepts?

Native concepts are ready-to-use building blocks for AI methods. They represent common data types you'll frequently work with: text, images, documents, numbers, and combinations thereof.

**Key characteristics:**

- **Pre-defined**: Built into Pipelex, no need to declare them
- **Structured**: Each has a corresponding Python data model
- **Universal**: Available across all pipelines and domains
- **Extensible**: You can refine them to create more specific concepts

## Available Native Concepts

Here are all the native concepts you can use out of the box:

| Concept | Description | Content Class Name |
|-----------------|-------------|---------------------|
| `Text` | A text | `TextContent` |
| `Markdown` | A text written in Markdown, which refines `Text` | `MarkdownContent` |
| `Image` | An image file | `ImageContent` |
| `Document` | A document: PDF, Office (Word, PowerPoint, Excel), web page, or a text file such as Markdown or CSV | `DocumentContent` |
| `Audio` | An audio recording | `AudioContent` |
| `Transcript` | The text of a recording, in segments | `TranscriptContent` |
| `TranscriptSegment` | A stretch of a transcript | `TranscriptSegmentContent` |
| `TextAndImages` | Text with its associated images | `TextAndImagesContent` |
| `Number` | A number | `NumberContent` |
| `YesNo` | The answer to a yes/no question, with an optional probability | `YesNoContent` |
| `Choice` | One option picked out of a declared set | `ChoiceContent` |
| `Rating` | A position on an ordered scale of described levels | `RatingContent` |
| `Date` | A calendar date, optionally with a time of day | `DateContent` |
| `Time` | A time of day, optionally with a UTC offset | `TimeContent` |
| `Page` | A document page with text, images, and optional page view | `PageContent` |
| `Dynamic` | A dynamic concept that adapts to context | `DynamicContent` |
| `JSON` | A JSON object | `JSONContent` |
| `Html` | HTML content with inner HTML and optional CSS class | `HtmlContent` |
| `SearchResult` | A web search result with answer and sources | `SearchResultContent` |
| `Composite` | A named composition of contents | `CompositeContent` |
| `Anything` | Any type of content | *No specific implementation* |

## Choosing among `Anything`, `JSON` and `Dynamic`

Three natives hold data whose shape your method does not describe, and each takes a different kind of input. Choose in this order:

1. **Data you already have as JSON objects: name it.** Declare a concept that refines `JSON`, with a plain-language description. It takes the object exactly as you have it, with no data model to write, and its name and description tell an agent or a reader what the object means, which a bare `JSON` does not. When you later want the fields validated, turn it into a concept with a structure.
2. **`JSON` or `JSON[]`** when the data has no name worth giving it. `JSON` is a JSON object, not any JSON value; a list of objects is `JSON[]`.
3. **`Anything`** when the pipe is generic over its input: it passes a value along or renders it, whatever it is. It is not the place to put JSON data.
4. **`Dynamic`** is not recommended for inputs for now: what a `Dynamic` input holds is still being settled. Never use it for a file: a prompt that prints an image or a document held by a `Dynamic` input is refused at run time (see [Files held by a Dynamic input](../pipes/pipe-operators/PipeLLM.md#files-held-by-a-dynamic-input)).

For example, a pipe summarizing orders from a shop's API names them:

```toml
[concept.Order]
description = "A customer order, as the shop's API returns it"
refines = "JSON"

[pipe.summarize_order]
type = "PipeLLM"
description = "Summarize a customer order"
inputs = { order = "Order" }
output = "Text"
prompt = """
Summarize this order in two sentences:

@order
"""
```

The input is the object itself, `{"order": {"id": 42, "items": [{"sku": "A-1", "quantity": 2}]}}`, and a list of orders would be declared `Order[]`.

## Native Concept Structures

Each native concept has a corresponding Python structure that defines its data model. Understanding these structures helps you work with the data they contain.

### TextContent

The simplest native concept:

```python
class TextContent(StuffContent):
    text: str | None = None
    url: str | None = None
    size: int | None = None
    mime_type: str | None = None
    preview: str | None = None
```

A text is held in one of two forms. **Inline**, `text` holds it. **Stored**, it lives in the run's storage and `url` points at it, as an image's URL points at its bytes; `size` (its length in bytes), `mime_type` (`text/plain` or `text/markdown`) and `preview` (the first few hundred characters, always the true start of the text) describe it without reading it. A text holds exactly one of `text` and `url`, and the three others only beside `url`. Read it in Python with `require_text()`, which returns the text in either form; see [Stored values](#stored-values) below.

**Use for:** Plain text outputs, summaries, descriptions, etc.

### MarkdownContent

A text written in Markdown. `Markdown` refines `Text`, and its content class keeps the fields of `TextContent`, its value holding the Markdown source:

```python
class MarkdownContent(TextContent):
    text: str | None = None  # the Markdown source, or None when it is stored at `url`
```

What sets it apart from `Text` is how it is shown: the HTML view, an HTML template and a PDF laid out without a template format a `Markdown` value and show a `Text` value as it is, so a stray `#` or `1.` in a plain text never turns into a heading or a list there. The terminal's pretty view is the exception: it renders both through Markdown.

As a `PipeLLM` output, `output = "Markdown"` gives a report whose headings, bold text, lists, tables and links are formatted downstream. The LLM writes free text, exactly as it does for `Text`:

```toml
[pipe.write_inspection_report]
type = "PipeLLM"
description = "Write site notes up as an inspection report"
inputs = { notes = "Text" }
output = "Markdown"
prompt = """
Write these site notes up as an inspection report in Markdown, with a heading for each area inspected.

@notes
"""
```

Read the report from a Python caller via `pipe_output.main_stuff_as_markdown.require_text()`.

**Refinement.** A `Markdown` value is accepted wherever a `Text` is: a pipe whose input is `Text` takes a `Markdown` report, and its prompt receives the source. The reverse does not hold: a `Text` value, or a concept that refines `Text`, is not accepted where a `Markdown` is required, since nothing says it was written as Markdown. To name a specific kind of report, declare a concept with `refines = "Markdown"`.

**As an input**, `Markdown` takes a string, as `Text` does: `"report": "# Roof\n\n- two cracked tiles"`, or the envelope form `{"concept": "Markdown", "content": "# Roof"}`.

**How it renders:**

- In a prompt, and in the plain and Markdown views, it is its source as it is. `pipelex run --save-main-stuff` writes that source verbatim as `main_stuff.md`.
- Its HTML view converts the Markdown to HTML rather than escaping it, so `main_stuff.html` and the HTML tab of `main_stuff_viewer.html` show the formatted report. Raw HTML inside the source is shown as text rather than passed through, and only URLs with a scheme, such as `https://example.com`, become links, so a file name like `README.md` stays text.
- Formatting it as HTML is bounded, under `[runtime.markdown_conversion]` in the runtime's `pipelex.toml`, which a deployment may raise or lower: about `max_characters` characters of Markdown, 500,000 by default, the `Markdown` values of one output taken together. A cell of a Markdown table counts as four characters, a short row counted as wide as its header row, and every 128 characters of the HTML, bounded before it is written, count as one. The lines of a code block count as text, even those that look like a table. A run's output past the limit is still delivered: `main_stuff.json` and `main_stuff.md` are written as usual, and `main_stuff.html` and the HTML tab of `main_stuff_viewer.html` say that the output is shown as plain text and show its Markdown as written. The viewer page also has the budget of one template render, and a hosted delivery leaves it out for an output past that, of millions of characters as a rule (see [pipelex run](../../tools/cli/run.md) for a local run). The pretty view, in the terminal and in the viewer's Pretty tab, formats a text as Markdown under the same limit, counted the same way, and shows one past it as written. In Python code, `rendered_html()` on such a value raises `MarkdownTooLargeError`, as `input.too_large`.
- The pretty view in the terminal renders it as Markdown.
- Its JSON form is `{"text": "..."}`, the same as a `Text`, or its stored form, `{"url": "...", "size": ..., "mime_type": "text/markdown", "preview": "..."}`.

**Inside an HTML template**, such as a `PipeCompose` template with `category = "html"`, `{{ report }}` prints a `Markdown` value as its converted HTML with no filter, while a `Text` value keeps being escaped. A `Markdown` field of a structure converts the same way, as in `{{ digest.summary }}`. `{{ report.text }}` is the Markdown source, escaped like any string. The `$report` sigil and `{{ report | format }}` print the converted HTML too, unless the template names another format, as in `{{ report | format("plain") }}`, which prints the Markdown source, escaped. The `@report` sigil wraps the source in tags for a prompt and is not meant for HTML templates.

**In a document**, a [`PipeDocGen`](../pipes/pipe-operators/PipeDocGen.md) step that prints a PDF without a template formats a `Markdown` value, with its headings, lists, tables, code and links, and prints a `Text` value as plain paragraphs.

**Use for:** Reports, summaries and write-ups an LLM writes to be read formatted, in an HTML page or a PDF.

### ImageContent

Represents an image with optional metadata:

```python
class ImageContent(StuffContent):
    url: str
    public_url: str | None = None
    source_prompt: str | None = None
    source_negative_prompt: str | None = None
    caption: str | None = None
    mime_type: str | None = None
    width: int | None = None
    height: int | None = None
    filename: str | None = None
```

**Fields:**

- `url`: Location of the image (a storage URI, an HTTP(S) URL, or a base64 data URL)
- `public_url`: A URL a viewer can open, which the runtime fills for every image input it normalizes, passed alone, in a list or in a structured field: the storage provider's link for a stored file (a `pipelex-storage://` reference, a `data:` URL or an uploaded local file), and the URL itself for an `http(s)` one unless the input names another. A stored file's link is signed when signed URLs are configured, so it expires: a template writing `{{ image.public_url }}` into HTML produces a report that stops showing the image once the link has expired.
- `source_prompt` / `source_negative_prompt`: The prompts used to generate the image (if applicable)
- `caption`: Descriptive text for the image
- `mime_type`: The MIME type of the image. For every image input, the runtime sets it at the start of the run from the file's own bytes, which win over a declared type (see [File formats are checked before the run](#file-formats-are-checked-before-the-run))
- `width` / `height`: Pixel dimensions — present together or not at all
- `filename`: Optional original filename

**Use for:** Photos, generated images, diagrams, screenshots.

An `Image` must hold an image file, such as PNG, JPEG or WebP. A run whose `Image` input, or an input of a concept refining `Image`, holds a file whose bytes say it is something else, a PDF for one, is refused before it starts. A scanned letter that arrives as a PDF belongs in a `Document` input.

### DocumentContent

Represents a document: a PDF, an Office file (Word, PowerPoint, Excel), a web page, or a text file such as Markdown, CSV, plain text, WebVTT captions or an email message.

```python
class DocumentContent(StuffContent):
    url: str
    public_url: str | None = None
    mime_type: str | None = None
    filename: str | None = None
    title: str | None = None
    snippet: str | None = None
```

**Fields:**

- `url`: Location of the document file, storage URL, or web page URL
- `public_url`: A URL a viewer can open, filled by the runtime for every document input it normalizes, exactly as for `ImageContent`: the storage provider's link for a stored file, which expires when signed URLs are configured, and the URL itself for an `http(s)` one
- `mime_type`: The MIME type of the document (e.g., "application/pdf", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"). For every document input, the runtime sets it at the start of the run from the file's own bytes, and keeps the declared type only when the bytes do not identify the file, as for plain text, Markdown or HTML
- `filename`: Optional filename of the document
- `title`: Optional title of the document or source
- `snippet`: Optional text snippet or excerpt from the document

In the HTML view, the document's title, or its address when it has none, is a link when the address (`public_url`, otherwise `url`) starts with `http://` or `https://`. Any other address, a storage reference or a local path, is written as text.

**Use for:** Contracts, invoices, reports, presentations, web pages, search source citations, any document file.

Which document formats a method can take depends on the models that read them: a `PipeExtract` step reads the formats its extract model declares, and a `PipeLLM` step the document formats its model declares. A Word document works with an extract model that reads Word files, and fails with one that reads only PDF.

**When a run converts an Office file.** A runtime with a document converter configured (`[runtime.document_conversion]`, off by default) hands a step the PDF of a Word, Excel or PowerPoint file, in its Office Open XML, legacy or OpenDocument form, when a model that may serve the step does not read the file's format and some model that may serve it reads PDFs, every member of a waterfall counting, or when a `PipeExtract` step whose model reads PDFs asks for page views. Only the model's input changes: the `Document` keeps its Office file, and the step's output and every later step see it as it was given. The PDF holds the file's printed pages, so comments, hidden sheets and speaker notes do not reach the model. See [Office File Conversion](../../features/office-file-conversion.md).

### AudioContent

Represents an audio recording: a meeting, a call, a voice note, or speech a method generated.

```python
class AudioContent(StuffContent):
    url: str
    public_url: str | None = None
    mime_type: str | None = None
    filename: str | None = None
    title: str | None = None
    duration_seconds: float | None = None
    source_text: str | None = None
```

**Fields:**

- `url`: The audio file URL: a storage URI, an HTTP(S) URL, or a base64 data URL
- `public_url`: A URL a listener can open, filled by the runtime for every audio input it normalizes, exactly as for `ImageContent` and `DocumentContent`
- `mime_type`: The MIME type of the audio file, under one canonical name per format: `audio/wav`, `audio/mpeg`, `audio/flac`, `audio/ogg`, `audio/mp4`, `audio/aac`, `audio/aiff`, `audio/x-caf`, `audio/webm`, `audio/x-matroska`, `audio/x-ms-wma`, `audio/3gpp`, `audio/3gpp2` and `audio/amr`. For every audio input the runtime reads (a `data:` URL, a local path or a `pipelex-storage://` reference), it sets it at the start of the run from the file's own container, and an `http(s)` URL, which is not fetched, keeps its declared type under its canonical name, so a recording declared `audio/x-wav`, or a WebM recording a browser names `video/webm`, is known by its canonical name
- `filename`: The original filename of the audio file
- `title`: The title of the recording
- `duration_seconds`: The length of the recording, in seconds, never negative
- `source_text`: The text that was spoken to generate the audio, present only on generated speech. Only the operator that synthesizes speech sets it, so its absence says nothing about how a recording was made

**Use for:** Meeting recordings, calls, interviews, voice notes, podcasts.

`Audio` is a file of its own kind: it refines neither `Image` nor `Document`, neither of them refines it, and their fields differ, so an `Audio` is never accepted where a `Document` is expected, nor a `Document` where an `Audio` is. A model does not listen to a recording through a prompt: a `PipeLLM` whose prompt or system prompt reads a variable that reaches an `Audio`, single or a list, and likewise a `PipeImgGen` (its prompt and negative prompt), a `PipeSearch` (its prompt), a `PipeJudge` (its prompt and every question) and a `PipeSpeechGen` (its text), such as `$recording` or `$meeting.recording`, is refused when the method loads, however the template writes the path: through a loop variable (`{% for meeting in meetings %}{{ meeting.recording }}`), a constant subscript (`meeting['recording']`, `meetings[0].recording`) or a list field of recordings, and the refusal points to `PipeTranscribe`, whose `Transcript` the prompt reads instead. A field of the recording that holds text, such as `$recording.title`, is read as text. Nor does a language model produce one: a `PipeLLM` whose output is an `Audio` is refused when the method loads, and points to [`PipeSpeechGen`](../pipes/pipe-operators/PipeSpeechGen.md). Asking whether a recording is there renders none of it, so it is not refused: the test of an `if` or of a conditional expression (`{% if recording %}`, `recording is defined`), the count of a list of recordings (`recordings|length`), and a loop over recordings that reads only their text fields (`{% for item in recordings %}{{ item.title }}{% endfor %}`), which is how the title of an optional `Audio?` input is read behind the guard it needs.

### TranscriptContent

Represents the text of a recording, in segments, whichever producer wrote it.

```python
class TranscriptSegmentContent(StuffContent):
    text: str
    speaker: str | None = None
    start_seconds: float | None = None
    end_seconds: float | None = None


class TranscriptContent(StuffContent):
    text: str
    segments: list[TranscriptSegmentContent]
    language: str | None = None
    duration_seconds: float | None = None
```

**Fields of a `Transcript`:**

- `text`: The whole transcript
- `segments`: The segments of the transcript, in the order spoken, keeping the spaces and punctuation around their words, so that their texts concatenated with nothing between them give `text` exactly. Always present: a producer that does not split its text gives a single segment holding all of it, and a recording in which nothing is said gives an empty `text` and no segment. Segments that miss only the whitespace `text` holds between them, as a structuring model's answer often does, are given it back rather than refused: `text` set to `A. B.` with the segments `A.` and `B.` becomes the segments `A.` and ` B.`. Any other difference is refused
- `language`: The language spoken in the recording, as a BCP 47 language tag such as `fr` or `en-US`, when the producer reports or was given one
- `duration_seconds`: The length of the recording, in seconds, when the producer reports one

**Fields of a `TranscriptSegment`:**

- `text`: The words of the segment
- `speaker`: Who speaks in the segment: a label such as `Speaker 1`, or a name, when the producer tells speakers apart
- `start_seconds`, `end_seconds`: When the segment starts and ends, in seconds from the start of the recording, when the producer reports them. A segment never starts after it ends

A producer never invents what it does not have: no speaker guessed, no time the model did not report, no language assumed. The runtime holds these rules on every transcript, so a transcript given as an input that breaks one, such as segments that do not rebuild its text, is refused naming the input. A `Transcript` or `TranscriptSegment` input takes its object bare, as the input form states it, such as `{"text": "Welcome aboard.", "segments": [{"text": "Welcome aboard."}]}`, or inside the explicit envelope. A prompt that reads a transcript reads its text, or, when its segments name speakers, one line per segment prefixed with its speaker.

**Use for:** What `PipeTranscribe` produces, minutes, interview notes, subtitles, any processing of what was said in a recording.

### File formats are checked before the run

At the start of every run, before any pipe runs, the runtime establishes the format of each image, document and audio input, including the items of a list and the fields of a structured input:

- A file given as a `data:` URL, a local path or a `pipelex-storage://` reference is identified from its first bytes. The identified type replaces any declared one, so a `data:image/png` URL holding a PDF is a PDF. An Office file whose bytes show only that it is a zip archive is known by its declared type or by its file name's extension (`.docx`, `.pptx`, `.xlsx`), and otherwise its format is unknown.
- A file the bytes do not identify, such as plain text, Markdown, CSV or HTML, keeps the type it was declared with.
- An audio input is identified by the runtime's own reading of its container (WAV, MP3, FLAC, Ogg, MP4 and M4A, AAC, AIFF, CAF, WebM, Matroska, WMA, 3GP and AMR), which wins over the declared type, and its type is always named by its format's canonical name: a WAV file is `audio/wav` whether it was declared `audio/x-wav` or `audio/wave`, and an audio-only WebM is `audio/webm` even when it was declared `video/webm`. Only an audio container counts: an ISO base media file is read as audio only under an MP4 or 3GP brand, so a HEIC or AVIF image or a QuickTime movie is not read as a recording and, since its bytes identify it, is refused, and a text file opening with a UTF-16 byte-order mark is not read as an MP3, so a file that is no recording is not taken for one.
- An `http(s)` URL is not fetched before the run, so its format is the type it was declared with, and only that type is checked. An `http(s)` URL with no declared type is not checked against what the model reads: the provider receives it as it is.

The run is then refused, with an input error naming the input, when:

- an `Image` input holds a file that is not an image, whatever reads it;
- an `Audio` input holds a file its bytes identify as something other than a recording, such as a PDF or an image, whatever reads it; a file its bytes do not identify, such as plain text, keeps its declared type and is left to the step that reads it;
- a document input is certain to reach a step whose model does not read its format: for example, Word transcripts batched into a `PipeExtract` whose extract model reads only PDF. The error names each input, its format, the step, the model and the formats that model reads.
- a document input known not to be a PDF is certain to reach a `PipeExtract` that asks for page views, which are drawn from a PDF whatever the step's model reads. A URL with no declared type is refused the same way when that step's model reads no PDF, since nothing it reads can give page views. See [Page views need a PDF](../pipes/pipe-operators/PipeExtract.md#page-views-need-a-pdf).

When the runtime has a document converter, an Office file that such a step would read as its PDF, as described under [DocumentContent](#documentcontent), is not refused: the run starts, and its log says which step will read which input as a PDF. Without a converter, a refusal that a converter would have avoided says so in its advice.

The check follows each input through the steps of the method: the items of a batch, the fields of a structured input, and what a binding step or a dotted `batch_over` binds, so a Word transcript at `cases[1].transcripts[0]`, batched through `batch_over = "cases.transcripts"` over a list of cases, is refused before the run. A list a binding gathers from a field that is not itself a list, such as `cases.attachment` over a list of cases, is not followed, and a step that reads its items refuses a file when it gets to it.

A step reached only through a `PipeCondition`, or a step that may be skipped because an optional input is absent, may never run, so the run is not refused on its account. If it does run, it refuses the file itself, with the same kind of input error. The same holds for files a run produces along the way.

### NumberContent

Represents numeric values:

```python
class NumberContent(StuffContent):
    number: Union[int, float]
```

**Use for:** Counts, calculations, metrics, scores.

### YesNoContent

Represents the answer to a yes/no question — a boolean verdict, and the probability that the answer is yes when its producer reports one:

```python
class YesNoContent(StuffContent):
    yes_no: bool
    probability: float | None = None  # from 0 to 1
```

Renders as `yes` or `no` when injected into a prompt, whatever the probability. Especially handy as a `PipeLLM` output for judgments — `output = "YesNo"` makes the model return a typed boolean instead of free text answering "yes"/"no":

```toml
[pipe.judge_is_urgent]
type = "PipeLLM"
description = "Decide whether a message is urgent"
inputs = { message = "Text" }
output = "YesNo"
prompt = "Is the following message urgent? Answer yes or no.\n\n$message"
```

Read the verdict from a Python caller via `pipe_output.main_stuff_as_yes_no.yes_no`.

**Use for:** Yes/no judgments, boolean classifications, presence/absence checks, pass/fail verdicts.

### The verdict natives: `YesNo`, `Choice` and `Rating`

`YesNo`, `Choice` and `Rating` are verdicts, and they follow one rule: **a verdict native requires its verdict and nothing else.** The verdict — the boolean, the option key, the level — is what every producer can state. Every measure of uncertainty beside it is optional and defined by what it means, never by how a producer computes it, so a producer that measures less fills in less, and one that measures nothing still writes a valid verdict. An unreported measure is absent: a bare yes is never a probability of 1.

```python
class ChoiceContent(StuffContent):
    choice: str  # the key of the selected option
    confidence: float | None = None  # from 0 to 1
    probabilities: dict[str, float] | None = None  # keyed by option key


class RatingContent(StuffContent):
    level: int  # the index of the selected level, 0 being the first
    label: str | None = None  # the selected level's label, when the scale declares labels
    confidence: float | None = None  # from 0 to 1
    probabilities: dict[str, float] | None = None  # keyed by level index written as text: "0", "1", ...
    position: float | None = None  # a continuous position, from 0 to the last level's index
```

A `Rating`'s `label` is not a measure. The MTHDS standard defines it as the name of the selected level, when the scale declares labels. A `PipeJudge` whose levels carry labels fills it with the label of the level it chose, copied from its declaration, and one whose levels carry none leaves it absent; a `PipeLLM` whose output is `Rating`, or any other producer, may fill it like any optional member. The `level` stays the verdict either way.

A `Choice` renders as its key, and a `Rating` as its label when it has one and as its level otherwise, so `$team` in a later prompt reads `billing`, and `$severity` reads `Workaround available` for a rating carrying that label and `1` for one carrying none. Branch on them with a `PipeCondition`: `expression = "team.choice"` routes by the key, and `expression = "'severe' if severity.level >= 2 else 'mild'"` by the level, which every `Rating` has, labelled or not.

A measure is only as good as its producer. A language model asked to fill a verdict — a `PipeLLM` whose output is `YesNo`, `Choice` or `Rating` — sees the uncertainty members, optional and described, and may fill them with its own estimate of its verdict. That estimate is worth having, and it is not the probability a dedicated judging model measures over the options it was given: a `Choice` written by a `PipeLLM` has no declared option set behind it, so its `probabilities` are keyed by whatever the model wrote. When a `PipeCondition` gates on a probability, read which producer wrote it, and guard against its absence: `approved.probability is not none and approved.probability >= 0.8`.

**Where a caller supplies a verdict, and where a producer reports one.** An input declared `YesNo` takes the bare verdict, `true` or `false`, and builds a `YesNo` with no probability; send its object form inside the explicit envelope when you have a probability to pass on. The input's JSON Schema in the method's contract states the verdict alone, `{"yes_no": …}`, so a form built from it asks for a checkbox and never for a probability. A result is read the other way: a `YesNo` a pipe produces is an object carrying `yes_no` and, when reported, `probability`, at every depth of the result. A `Choice` or `Rating` input is provided in its envelope, `{"concept": "native.Choice", "content": {"choice": "billing"}}`, since a bare `"billing"` would read as a text.

**Use for:** `Choice` for routing and classification over a declared set of options, `Rating` for grading on an ordered scale whose levels are described, and both wherever a method branches on a verdict and may weigh how sure its producer was.

### DateContent

Represents a calendar date, as precise as its source states — a required `date` plus an optional time of day:

```python
class DateContent(StuffContent):
    date: datetime.date
    time: datetime.time | None = None
```

The time is present only when the source states one — the concept never invents a time, so an LLM extracting "delivery by March 15" produces a date with no time, while a ticket's "7 Jul 2026, 15:40" keeps the time (and its UTC offset, when stated). It renders as ISO 8601 truncated to the stated precision (`2026-07-07`, or `2026-07-07T15:40:00+02:00`) when injected into a prompt. As a `PipeLLM` output, `output = "Date"` makes the model return the two-field structure:

```toml
[pipe.extract_departure]
type = "PipeLLM"
description = "Extract the scheduled departure from a ticket"
inputs = { ticket = "Ticket" }
output = "Date"
prompt = "Extract the scheduled departure from this ticket: $ticket"
```

As a pipeline input, a top-level TOML date or datetime literal maps to `Date` directly (`departure = 2026-07-07T15:40:00+02:00`); read it from a Python caller via `pipe_output.main_stuff_as_date`.

### TimeContent

Represents a time of day, as precise as its source states — never attached to an invented date:

```python
class TimeContent(StuffContent):
    time: datetime.time
```

The UTC offset is kept on the `time` when the source states one, exactly as `Date` handles its optional time. It renders as ISO 8601 (`15:40:00`, or `15:40:00+02:00`) when injected into a prompt. As a pipeline input, a top-level TOML time-of-day literal maps to `Time` directly (`opening = 09:00:00`).

**Use for:** Opening hours, schedules, times of day with no specific date.

**Use for:** Issue dates, due dates, dates of birth, departures, effective/termination dates — any date found on a document. For a date value without any date attached (a bare time of day), degrade to `Text`.

### TextAndImagesContent

Combines text with one or more images:

```python
class TextAndImagesContent(StuffContent):
    text: Optional[TextContent]
    images: Optional[List[ImageContent]]
    raw_html: Optional[str]
```

**Fields:**

- `text`: The text content
- `images`: A list of images extracted from the content
- `raw_html`: The raw HTML of the fetched page, when requested via `include_raw_html`

**Use for:** Rich content combining text and visuals, extracted document content, reports with diagrams.

### PageContent

Represents a document page with both content and visual representation:

```python
class PageContent(StructuredContent):
    text_and_images: TextAndImagesContent
    page_view: Optional[ImageContent] = None
```

**Fields:**
- `text_and_images`: The extracted text and embedded images from the page
- `page_view`: A screenshot or rendering of the entire page

Written as text, in a prompt or in the `main_stuff.md` of a run's output, a page is its text alone. A prompt sends its images with [`| with_images`](../pipes/pipe-operators/PipeLLM.md#pages-and-structures-holding-images).

**Use for:** Document pages extracted by `PipeExtract`, individual pages from multi-page documents.

### DynamicContent

A flexible concept that adapts to context:

```python
class DynamicContent(StuffContent):
    # Dynamic content that can adapt to context
    # Structure is flexible and determined at runtime
    pass
```

**Use for:** Methods where the content structure isn't known in advance.

### JSONContent

A concept that represents a JSON object. This enables pipes to receive as input or to output any JSON object.

```python
class JSONContent(StuffContent):
    json_obj: dict[str, Any] | None = None
    url: str | None = None
    size: int | None = None
    mime_type: str | None = None
    preview: str | None = None
```

Like a text, a JSON object is held inline in `json_obj`, or stored at `url` as its serialized form, with `mime_type` `application/json`; read it in Python with `require_json_obj()`. See [Stored values](#stored-values).

A `JSON` input takes a JSON object as it is, `{"a": 1}`, and its inputs template shows the bare object; `JSON[]` takes a list of objects. `JSON` is a JSON object, not any JSON value, so a string or a number there is refused. The explicit form carries the content form: `{"concept": "JSON", "content": {"json_obj": {"a": 1}}}`.

**Use for:** Data you already have as JSON objects, preferably through a concept that refines `JSON` (see [Choosing among `Anything`, `JSON` and `Dynamic`](#choosing-among-anything-json-and-dynamic)).

### HtmlContent

Represents HTML content with styling:

```python
class HtmlContent(StuffContent):
    inner_html: str | None = None
    css_class: str | None = None
    url: str | None = None
    size: int | None = None
    mime_type: str | None = None
    preview: str | None = None
```

**Fields:**

- `inner_html`: The inner HTML of the content, when it is held inline
- `css_class`: The CSS class applied to the wrapping element, optional — content that needs no wrapper simply omits it, and the HTML rendering then returns the raw `inner_html` with no wrapping `div`. It stays inline in both forms.
- `url`, `size`, `mime_type` (`text/html`) and `preview`: the stored form, as for a [text](#stored-values)

Read the markup in Python with `require_inner_html()`.

**Use for:** Rendered HTML fragments, styled content blocks, HTML-based reports.

#### HTML results are untrusted

!!! warning "Pipelex does not protect whoever opens an HTML result"
    An `Html` value is rendered as it is, scripts included. Its markup can come from the method, from its inputs, from a model's answer or from a web page a step fetched, and Pipelex neither removes scripts from it nor limits what they do in a browser. This holds for the value itself, for `main_stuff.html` and for the HTML tab of `main_stuff_viewer.html`.

Treat an HTML result as you would a page from an unknown site:

- Open it only when you trust the method and everything that went into the run.
- In your own application, never insert it into one of your pages. Show it in an `<iframe>` with the `sandbox` attribute and without `allow-same-origin`, or serve it from a domain that holds no session and no data of yours.
- When you need only the words, declare the output as `Text` or `Markdown`. The HTML view of a `Markdown` value shows raw HTML as text.

### Stored values

A `Text`, `Markdown`, `Html` or `JSON` value may live in storage and travel as a reference, exactly as an image or a document does, so that a long page, a fetched web page or a large JSON document need not be copied into every step, trace event and result that carries it. The value field is then absent, and the content carries `url`, `size`, `mime_type` and `preview` instead:

```json
{"url": "pipelex-storage://…/generated/…/value.txt", "size": 48213, "mime_type": "text/plain", "preview": "Page 1. The parties agree…"}
```

A value holds exactly one of the two forms. Pipelex stores a value past the size threshold by itself, where it is produced or received: a run's inputs when it starts, a `PipeLLM`'s text, the pages a `PipeExtract` step returns and the values a `PipeFunc` returns (see [Cloud Storage](../../features/cloud-storage.md#large-texts)). The threshold is `inline_text_max_bytes` under `[runtime.storage]`, 4096 bytes by default. A stored value is loaded where a step reads it, under the same read rules as an image, so a run never reads a stored value another run owns: a `PipeLLM` or `PipeStructure` prompt, a `PipeCondition` expression, a `PipeCompose` template and the other templates a step renders, a `PipeDocGen` step, which prints every input whole, and a `PipeFunc`, whose function gets every stored value of its inputs loaded before it runs. A value is read up to `max_fetch_bytes` under `[runtime.network]`, and a larger one fails the run with `input.too_large`.

A caller may give a text input as a URL rather than as its text, a `pipelex-storage://` reference to a text it uploaded, an `https://` URL or a `data:` URL:

```json
{"notes": {"concept": "Text", "content": {"url": "pipelex-storage://…/uploads/notes.txt"}}}
```

Only a caller or the runtime writes such a URL. A model generating a structured output writes the value itself, and an answer that gives a `url` for one of these values is refused as one that does not match its structure.

The URL a caller gives is kept as given and read where a step reads it, its bytes decoded as UTF-8. On a hosted run, a storage reference the run may not read is refused when the run starts, naming the input. Bytes that are not UTF-8, or a JSON value that is not an object, fail the run with `input.file_unreadable`, naming the input.

In Python, `require_text()`, `require_inner_html()` and `require_json_obj()` return the value in either form, once a stored one has been loaded. Code that can read storage loads it with `load_stored_value` (`pipelex.core.stuffs.stored_value_loader`); reading or rendering a stored value that was never loaded raises `StoredValueNotLoadedError` rather than printing nothing.

### SearchResultContent

Represents the result of a web search query. Produced by `PipeSearch`:

```python
class SearchResultContent(StuffContent):
    answer: str
    sources: list[DocumentContent] = Field(default_factory=empty_list_factory_of(DocumentContent))
```

**Fields:**

- `answer`: The synthesized answer text from the search
- `sources`: A list of `DocumentContent` source citations (each with `url`, `title`, and `snippet`)

**Use for:** Web search results, research findings, information retrieval with citations.

### CompositeContent

An untyped named composition of contents. Produced by `PipeParallel` when its output is `Composite`:

```python
class CompositeContent(StuffContent):
    model_config = ConfigDict(extra="allow")
```

Each named sub-content is a top-level field of the composite — there is no wrapper key, so the serialized shape matches what a bespoke structured concept with the same field names would produce. Its Markdown view reads a sub-content held in storage as its value, as a structured concept's does, and its JSON keeps the reference.

**Use for:** Combining parallel branch results without declaring a bespoke concept.

### Anything

`Anything` has no content class of its own: an `Anything` value is held in the content class matching what it is.

- **As an input**, it takes any JSON value but an array or null. A string, a number, a boolean or an object becomes text, a number, a yes/no or a JSON object, and the input keeps the `Anything` concept. A typed envelope, `{"concept": "Text", "content": "hi"}`, hands it a specific concept, which it keeps, since every concept satisfies `Anything`. `Anything[]` takes a list of such values.
- **As an output**, it promises nothing narrower: a pipe declared to output `Anything` may produce any concept.

**Use for:** Pipes that are generic over their input, passing a value along or rendering it whatever it is.

## Using Native Concepts

Native concepts can be used directly in your pipeline definitions without any additional setup:

### In Pipe Inputs

```toml
[pipe.analyze_document]
type = "PipeLLM"
description = "Analyze a document"
inputs = { document = "Document" }
output = "Text"
prompt = """
Analyze this document and provide a summary:

@document
"""
```

### In Pipe Outputs

```toml
[pipe.process_image]
type = "PipeLLM"
description = "Describe an image"
inputs = { photo = "Image" }
output = "Text"
prompt = "Describe what you see in this image: $photo"
```

### With Page Content

The `Page` concept is particularly useful with `PipeExtract`:

```toml
[pipe.extract_pages]
type = "PipeExtract"
description = "Extract content from a document"
inputs = { document = "Document" }
output = "Page[]"
```

This extracts each page with both its text/images and a visual representation.

### In Complex Methods

```toml
[pipe.create_report]
type = "PipeSequence"
description = "Generate a report with text and images"
inputs = { data = "Text" }
output = "TextAndImages"
steps = [
    { pipe = "analyze_data", result = "analysis" },
    { pipe = "create_charts", result = "charts" },
    { pipe = "combine_content", result = "report" }
]
```

## Refining Native Concepts

You can create more specific concepts by refining native ones—for example, creating an `Invoice` concept that refines `Document` or a `ProductPhoto` that refines `Image`. This gives you semantic clarity while inheriting the native concept's structure.

**For complete details on refinement syntax, type compatibility, limitations, best practices, and future features, see [Refining Concepts](refining-concepts.md).**

## When to Use Native Concepts

Use native concepts directly when:

- ✅ Working with simple, unstructured data
- ✅ The native structure is sufficient for your needs
- ✅ You want maximum interoperability across pipes
- ✅ Prototyping and quick experiments

Refine native concepts when:

- ✅ You need semantic specificity (e.g., `Invoice` vs `Document`)
- ✅ You want to add custom structure on top of the base structure
- ✅ Building domain-specific methods
- ✅ Need type safety for specific document types

## Common Patterns

### Text Processing

```toml
[pipe.summarize]
type = "PipeLLM"
description = "Summarize any text"
inputs = { content = "Text" }
output = "Text"
prompt = """
Summarize this content:

@content
"""
```

### Document Extraction

```toml
[pipe.extract_pages]
type = "PipeExtract"
description = "Extract content from a document"
inputs = { document = "Document" }
output = "Page[]"

[pipe.analyze_pages]
type = "PipeLLM"
description = "Analyze pages"
inputs = { pages = "Page[]" }
output = "Text"
prompt = """Analyze those pages: 
@pages
"""

[pipe.extract_and_analyze]
type = "PipeSequence"
description = "Extract and analyze a document"
inputs = { document = "Document" }
output = "Text"
steps = [
    { pipe = "extract_pages", result = "pages" },
    { pipe = "analyze_pages", result = "analysis" }
]
```

### Multi-Modal Processing

```toml
[pipe.analyze_with_context]
type = "PipeLLM"
description = "Analyze image with text context"
inputs = { image = "Image", context = "Text" }
output = "Text"
prompt = """
Given this context: $context

Analyze this image: $image
"""
```

### Web Search

```toml
[pipe.search_topic]
type = "PipeSearch"
description = "Search the web for information"
inputs = { topic = "Text" }
output = "SearchResult"
model = "$standard"
prompt = "What is $topic?"
```

## Related Documentation

- [Define Your Concepts](define_your_concepts.md) - Learn about concept semantics
- [Inline Structures](inline-structures.md) - Add structure to refined concepts
- [Python StructuredContent Classes](python-classes.md) - Advanced customization
- [MTHDS Language Tutorial](../../get-started/mthds-language-tutorial.md) - Use native concepts in pipelines

