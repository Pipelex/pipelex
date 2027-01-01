---
title: "Image Handling in LLM Prompts"
description: "How Pipelex routes images to LLM calls — a template-driven inclusion model where prompts control exactly which images are sent."
---

# Image Handling in LLM Prompts

This document describes how Pipelex handles images in PipeLLM prompts. The system implements a **prompt template-driven inclusion model** where images are sent to the LLM if and only if the prompt templates explicitly reference them.

Both `prompt` (user prompt) and `system_prompt` support image references using the same syntax.

---

## Design Principle

Images are included based on **what the prompt template references**, not on **what the input types contain**.

| Scenario | Images Sent? |
|----------|-------------|
| Input is `Image`, prompt template uses `@image` or `$image` | Yes |
| Input is `Page` with nested images, prompt template uses `@page` or `$page` | No |
| Input is `Page` with nested images, prompt template uses `{{ page \| with_images }}` | Yes |

This design prevents accidental image leakage and gives prompt template authors explicit control over what visual content reaches the LLM.

!!! info "Why Prompt Template-Driven?"
    Sending images to LLMs costs tokens and processing time. Prompt template-driven inclusion ensures you only pay for images you actually need the LLM to see.

---

## Three Reference Kinds

The system recognizes three distinct ways images can be referenced in prompt templates:

```
ImageReferenceKind
├── DIRECT       → Variable is ImageContent itself
├── DIRECT_LIST  → Variable is list[ImageContent] or Image[]
└── NESTED       → Variable is struct with nested images, using | with_images filter
```

### DIRECT References

When a prompt template variable directly points to an `Image` type:

```toml
[pipe.describe_photo]
inputs = { photo = "Image" }
prompt = "Describe this photo: @photo"
```

The image is automatically included. The `@photo` (or `$photo`) reference renders as `[Image 1]` in the prompt text.

### DIRECT_LIST References

When a prompt template variable points to an `Image[]` (list of images):

```toml
[pipe.analyze_gallery]
inputs = { photos = "Image[]" }
prompt = "Analyze these photos: $photos"
```

All images in the list are included. The `$photos` (or `@photos`) reference renders as:
```
[Image 1]
[Image 2]
[Image 3]
```

### Images Read Through a Field

A dotted path is followed through the structure of the input to the field it names. `$page.page_view` reaches one image, a DIRECT reference, and `$page.text_and_images.images` reaches a list of them, a DIRECT_LIST reference. Two rules, which a document field follows too, apply to a field and not to an input that is itself an image:

- **The field is sent only where the template prints it.** Asking whether it is there (`{% if page.page_view %}`), counting a list or looping over it for its captions makes no reference (`template_printed_paths.py`).
- **A field that holds no image in a run takes no number and sends nothing**, so a guard around an optional field decides what the prompt says.

### Images Read in a Loop

`{% for page in pages %}{{ page.page_view }}{% endfor %}` prints an image of each item of `pages`. The analysis binds the loop variable to an item of the list it iterates, so the reference it makes has a path crossing the list, `pages[].page_view` (`template_item_files.py`). A document is referenced the same way.

A loop may skip items, so which files are sent is known only once it has run. The files at such a path therefore take no number in advance: `PromptFiles` finds them in the value when the prompt is rendered, and gives each its number the first time a template prints it, after every image read directly. An image never printed is never sent. Each file is named after the item it came from, `pages[2].page_view`, in an error about it.

The documents at such a path are also found before the prompt is handed to its leaf, since an Office file may have to be converted to PDF first. They travel as `unnumbered_documents` in the `PromptFileRegistrations`. All of them are prepared, whatever the loop then prints. One that cannot be sent, because it has no address, or one too long, or its conversion failed for a fault of the file, does not stop the step there: its problem travels beside it as `unsendable_documents`, and the render raises it, as an `UnsendablePromptDocumentError`, only when a template prints that document. A failure that is not the file's own, such as a converter that cannot be reached or a read refused for security, stops the step at once.

### Lists of Structures Printed Whole

A field holding a list of structures, themselves holding images, is no list of images: it is written as text, and `| with_images` sends its images.

### NESTED References

When a struct contains images but isn't itself an image type, you must explicitly request image extraction:

```toml
[pipe.describe_document]
inputs = { page = "Page" }
prompt = "{{ page | with_images }}"
```

Without `| with_images`, only the text representation is sent. With it, nested images are extracted and included.

The text representation says little of the images:

- **A `Page` or a `TextAndImages` is written as its text.** Its images and its page view leave no trace in the prompt.
- **An image, a document or a recording held in a field of another structure is written as the fields it has**: its `url`, its caption or title, its MIME type. Its `public_url` is left out, since it may be a signed link, which is a credential that expires and is often longer than the text around it. Its empty fields are left out too. The bytes of a `data:` URL are replaced by a description.

The same text is written in the `main_stuff.md` of a run's output. A template that asks for another format by name, with `format("json")` or `format("html")`, still writes the `public_url`, and so does one that reads the field itself.

In the code, a content says what it is written as inside another one with `rendered_held_form()` (the `HeldFormRenderable` protocol in `pipelex/tools/typing/pydantic_utils.py`).

The structure may hold its images in a field, in a list, in a list of structures or in a structure nested at any depth. The filter is refused when the method loads if the structure holds no image anywhere, if the input is itself an `Image` (write `$image` or `@image`), or if the input is `Dynamic` or `Anything`, since nothing says what those hold.

---

## System Prompt Support

Images can be referenced in both `system_prompt` and `prompt` using identical syntax:

```toml
[pipe.analyze_with_context]
inputs = { context_image = "Image", query_image = "Image" }
system_prompt = "You are analyzing images. Here is context: $context_image"
prompt = "Now analyze this image: $query_image"
```

### Global Numbering

When images appear in both prompts, they share a **global sequential numbering**:

1. **System prompt images are extracted first** - they get lower numbers (`[Image 1]`, `[Image 2]`, etc.)
2. **User prompt images are extracted second** - they continue the sequence (`[Image 3]`, `[Image 4]`, etc.)

This ensures consistent numbering across the entire prompt sent to the LLM.

### Example

```toml
[pipe.compare_styles]
inputs = { reference = "Image", subject = "Image" }
system_prompt = "Use this reference image for style comparison: $reference"
prompt = "Analyze the style of this image: $subject"
```

Results in:

- System prompt: `"Use this reference image for style comparison: [Image 1]"`
- User prompt: `"Analyze the style of this image: [Image 2]"`

Both images are sent to the LLM in order: `[Image 1]` (reference), `[Image 2]` (subject).

---

## The `| with_images` Filter

The `with_images` filter is the key mechanism for extracting images from complex structures.

### What It Does

1. Walks the structure recursively
2. Finds all `ImageContent` instances
3. Registers each image with a sequential number
4. Returns the text representation with `[Image N]` tokens inline

### Example Output

Given a `Page` with text and images:

```python
PageContent(
    text_and_images=TextAndImagesContent(text=TextContent(text="Welcome to the guide"), images=[ImageContent(url="...")]),
    page_view=ImageContent(url="..."),
)
```

The filter produces:

```
text_and_images: Welcome to the guide
[Image 1]
page_view: [Image 2]
```

### When to Use It

| Structure | Without Filter | With Filter |
|-----------|---------------|-------------|
| `Page` | The page's text only | Text + images |
| `Document` | Text only | Refused: a `Document` holds no image field |
| `list[Article]` | Text only | Text + all nested images |
| Custom struct with images | Its fields, each image as its address and caption | Text + images |

---

## Architecture

### Component Overview

```mermaid
flowchart TB
    subgraph FT["FACTORY TIME"]
        direction TB
        BP["PipeLLMBlueprint"]
        TA["TemplateImageAnalyzer"]
        IR["ImageReference[]"]

        BP -->|"template + inputs"| TA
        TA -->|"analyzes"| IR
    end

    subgraph RT["RUNTIME"]
        direction TB
        WM["Working Memory"]
        REG["ImageRegistry"]
        FLT["with_images filter"]
        LP["LLMPrompt"]

        WM -->|"values"| FLT
        FLT -->|"registers"| REG
        REG -->|"images"| LP
    end

    FT -->|"image_references"| RT
```

### Factory Time: Prompt Template Analysis

When a PipeLLM is created from a blueprint, the `TemplateImageAnalyzer` examines both `prompt` and `system_prompt` templates. The factory reaches it through `analyze_template_file_references` (`pipelex.pipe_operators.shared.template_file_references`), the one analysis PipeLLM, PipeImgGen and PipeJudge share, which also finds the documents a template reads and marks each reference with whether its root input is declared optional:

1. **Parse prompt template AST** - Extract all variable references with their filters
2. **Resolve types** - Look up each variable's type from input specifications
3. **Determine reference kind** - Based on type and filters applied
4. **Check nested references** - For NESTED references, count the image fields the structure holds at any depth, lists included, which must be at least one and at most [`max_nested_image_paths`](../configuration/config-technical/library-config.md)

A reference keeps the path the template reads and its kind. It does not list where a structure holds its images: the `with_images` filter finds them in the value itself when the prompt is rendered.

```python
# Stored in PipeLLM after analysis
user_image_references = [ImageReference(variable_path="page", kind=ImageReferenceKind.NESTED)]
system_image_references = [ImageReference(variable_path="context_image", kind=ImageReferenceKind.DIRECT)]
```

### Runtime: Image Collection

The first three steps run in the operator, which prepares the prompt without rendering it (`prepare_llm_prompt`), and hands their registrations to the content-generation leaf; the leaf loads any stored value the prompt reads and runs the rest (`render_llm_prompt`), so the numbering is the same wherever the leaf runs. When the prompt is built:

1. **Create registry** - Fresh `ImageRegistry` for this prompt; a reference whose root input is optional and was not given is skipped here, taking no number, so the template's guard renders it out
2. **Extract system prompt images first** - Direct and list references from `system_prompt` are processed first, getting lower numbers
3. **Extract user prompt images second** - Direct and list references from `prompt` continue the numbering sequence
4. **Inject registry into context** - Registry available to Jinja2 filters for nested image extraction
5. **Render both templates** - `with_images` filter populates registry during rendering
6. **Collect images** - Retrieve all registered images after rendering
7. **Build prompt** - Both texts have tokens, images in separate list

---

## Data Flow

```mermaid
flowchart TB
    subgraph FT["FACTORY TIME"]
        direction TB
        PT[/"PipeLLM Blueprint"/]
        TA["TemplateImageAnalyzer"]
        IR[("ImageReference[]")]

        PT -->|"prompt + inputs"| TA
        TA -->|"analyzes"| IR
    end

    subgraph RT["RUNTIME"]
        direction TB
        WM[("Working Memory")]
        REG["ImageRegistry"]
        RENDER["with_images filter"]
        LP[/"LLMPrompt"/]

        WM -->|"values"| RENDER
        RENDER -->|"registers"| REG
        REG -->|"images"| LP
    end

    IR -->|"image_references"| RT
```

**Factory Time**: The `TemplateImageAnalyzer` parses both `system_prompt` and `prompt` templates, finds variables with image types or the `| with_images` filter, looks up their types, and checks that a structure read with the filter holds images.

**Runtime**: System prompt images are extracted first, then user prompt images, ensuring global sequential numbering. Values with nested images are passed through the `with_images` filter, which registers images to the `ImageRegistry` and returns text with `[Image N]` tokens. The final `LLMPrompt` contains both texts and the collected images.

---

## Image Registry

The `ImageRegistry` manages image numbering during prompt construction.

### Key Properties

- **0-based indices, 1-based display** - `register_image` returns a 0-based index; the 1-based `[Image N]` display number is produced at render time
- **Sequential** - Images numbered in order of registration
- **Deduplicated** - Same URL gets same index

```python
class ImageRegistry:
    def register_image(self, image: Any) -> int:
        """Register an image and return its 0-based index. Same URL = same index."""
        if image.url in self._image_urls:
            # Find existing index
            for index, existing in enumerate(self._images):
                if existing.url == image.url:
                    return index
        self._images.append(image)
        self._image_urls.add(image.url)
        return len(self._images) - 1
```

### Deduplication Example

If the same image appears in multiple places:

```python
# First registration
registry.register_image(img_a)  # Returns 0

# Second registration of same URL
registry.register_image(img_a)  # Returns 0 (not 1)

# Different image
registry.register_image(img_b)  # Returns 1
```

---

## Working with StuffArtefact

Values from working memory arrive wrapped in `StuffArtefact`, a thin delegation adapter that provides template-friendly access to content fields.

### Template Access

StuffArtefact delegates attribute access to the underlying content:

```python
# In template: {{ page.title }}
# StuffArtefact delegates to: page._stuff.content.title
```

### Filter Handling

The `with_images` filter uses the `ImageRenderable` protocol to handle StuffArtefact transparently:

```python
# StuffArtefact implements ImageRenderable
if isinstance(value, ImageRenderable):
    return value.render_with_images(registry=registry, text_format=text_format)


# StuffArtefact.render_with_images() delegates to content
def render_with_images(self, *, registry, text_format) -> str:
    return self._stuff.content.render_with_images(registry=registry, text_format=text_format)
```

!!! note "ImageRenderable Protocol"
    The `ImageRenderable` protocol uses `@runtime_checkable` to enable `isinstance()` checks without importing concrete types—avoiding circular imports between the Jinja2 layer and domain layer.

For detailed information on StuffArtefact's delegation pattern and the ImageRenderable protocol, see [:material-code-braces: StuffArtefact & Image Rendering](./stuffartefact-and-image-rendering.md).

---

## Validation

The system validates image usage at both factory time and runtime:

### Factory Time

| Condition | Error |
|-----------|-------|
| `\| with_images` on a type with no nested images (including a direct `Image`) | `WithImagesFilterError`: "Filter '\| with_images' used on variable 'X' but the type has no nested images. Remove the filter or use a type with nested images." |

### Runtime

| Condition | Error |
|-----------|-------|
| `with_images` on undefined value | "Cannot use with_images filter on undefined value" |
| `with_images` on non-ImageRenderable type (e.g., string) | "The with_images filter received a X which does not implement the ImageRenderable protocol. This filter requires StuffArtefact, StuffContent subclasses, or lists containing such types. Did you accidentally apply another filter first that converted to string?" |

The runtime check catches cases where filter chaining converts structured data to a string before `with_images` runs (e.g., `{{ pages | tag | with_images }}`).

---

## Prompt Template Syntax Reference

### Direct Image

```toml
inputs = { photo = "Image" }
prompt = "$photo"
```

### Image List

```toml
inputs = { gallery = "Image[]" }
prompt = "$gallery"
```

### Multiple Image Lists

```toml
inputs = { before = "Image[]", after = "Image[]" }
prompt = """
Before: $before

After: $after
"""
```

### Nested Images

```toml
inputs = { report = "Report" }
prompt = "{{ report | with_images }}"
```

### Mixed

```toml
inputs = { cover = "Image", pages = "Page[]" }
prompt = """
Cover: $cover

Pages:
{{ pages | with_images }}
"""
```

!!! warning "Filter Chaining: Order Matters"
    The `with_images` filter extracts images from structured data and returns a string with `[Image N]` tokens. The `tag` filter wraps its input in tags (```...``` or XML). **Order matters** when chaining these filters.

    **What works:**

    - ✅ `{{ pages | with_images }}` - extracts images with tokens
    - ✅ `{{ pages | tag }}` - formats text output (no images)
    - ✅ `{{ pages | with_images | tag }}` - extracts images, then wraps result in tags
    - ✅ `{{ pages | first | with_images }}` - non-terminal filter before `with_images` is fine

    **What doesn't work:**

    - ❌ `{{ pages | tag | with_images }}` - `tag` stringifies first, so `with_images` receives a string and can't extract images

    **Rule of thumb:** `with_images` must receive structured data to extract images. Place it before any filter that converts to string (like `tag`).

---

## Files Reference

### Core Implementation

| File | Purpose |
|------|---------|
| `pipelex/kernel/prompt_references.py` | `ImageReference` and `ImageReferenceKind` models |
| `pipelex/kernel/llm_prompt_content.py` | Run-time prompt assembly — image collection, registry, placeholders |
| `pipelex/pipe_operators/shared/template_image_analyzer.py` | Factory-time template analysis |
| `pipelex/tools/jinja2/image_registry.py` | Runtime image tracking |
| `pipelex/tools/jinja2/jinja2_with_images_filter.py` | The `with_images` filter implementation |

### Supporting Files

| File | Purpose |
|------|---------|
| `pipelex/tools/jinja2/jinja2_required_variables.py` | `VariableReference` for filter detection |
| `pipelex/pipe_operators/llm/llm_prompt_blueprint.py` | The parsed `.mthds` prompt, holding the image references and mapping down to the kernel |

---

## Next Steps

- [:material-book-open: Learn about PipeLLM](../building-methods/pipes/pipe-operators/PipeLLM.md){ .md-button }
- [:material-sitemap: Architecture Overview](./architecture-overview.md){ .md-button }
