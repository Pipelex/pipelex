---
description: "PipeExtract extracts structured content from documents (PDF, images, web pages). Turn documents into structured data for your AI methods."
---

# PipeExtract

The `PipeExtract` operator extracts structured content from documents. For PDFs and images, it performs OCR to extract text, embedded images, and full-page renderings. For web pages, it fetches and extracts page content.

## How it works

`PipeExtract` takes a single input, which must be a `Document` or an `Image` (or a concept that refines one of them). The document URL can be a file path, a storage URL, or a web page URL. It processes the input and produces a list of `PageContent` objects. Each `PageContent` object encapsulates all the information extracted from one page.

The output is always a list. If the input is a single image, the output still contains one `Page` item.

### The `PageContent` Structure

The `PageContent` object has the following structure:

-   `text_and_images`: Contains the main extracted content.
    -   `text`: The recognized text from the page as a `TextContent`.
    -   `images`: A list of any images found embedded within the page. An image the document shows in several places is stored once, and each place lists it with its own caption and size.
-   `page_view`: An `ImageContent` object representing a full visual rendering of the page.

## Configuration

`PipeExtract` is configured in your pipeline's `.mthds` file.

### Extraction Models and Backend System

PipeExtract uses the unified inference backend system to manage extraction models. This means you can:

- Use different extraction providers (Mistral OCR, Linkup Fetch, local PDF extraction via internal backend, etc.)
- Configure extraction models through the same backend system as LLMs and image generation models
- Use extraction presets for consistent configurations across your pipelines
- Route extraction requests to different backends based on your routing profile

Common extraction model handles:

- `mistral-ocr`: Mistral's OCR model for high-quality text and image extraction
- `pypdfium2-extract-pdf`: Local PDF text extraction (no API calls required)
- `linkup-fetch`: Web page content extraction from URLs

Common model aliases:

- `@default-extract-web-page`: Default for web page extraction (Linkup Fetch)
- `@default-extract-document`: Default for document extraction (Mistral OCR, falling back to local PDF text extraction with pypdfium2)
- `@default-text-from-pdf`: Fast local PDF text extraction (pypdfium2)

Extraction presets are defined in your model deck configuration and can include parameters like `max_nb_images` and `image_min_size`.

### MTHDS Parameters

| Parameter                   | Type    | Description                                                                                                                              | Required |
| --------------------------- | ------- | ---------------------------------------------------------------------------------------------------------------------------------------- | -------- |
| `type`                      | string  | The type of the pipe: `PipeExtract`                                                                          | Yes      |
| `description`               | string  | A description of the extraction operation.                                                                   | Yes      |
| `inputs`                    | Fixed  | The value must be of concept `Document` or `Image` (or a concept that refines one of them). For web page extraction, the Document holds a web URL.                                                     | Yes       |
| `output`                    | string  | The output concept produced by the extraction operation. Use `Page[]`.                                  | Yes      |
| `max_page_images`           | integer or null | Maximum number of images to extract from pages: `null` (or omit) for unlimited, `0` for no images, or a positive integer to limit. Defaults to the value in your Extract model preset. | No       |
| `page_views`                | boolean | If `true`, a high-fidelity image of each page will be included in the `page_view` field. Only a PDF has pages to draw: see [Page views need a PDF](#page-views-need-a-pdf). Defaults to `false`. | No       |
| `page_views_dpi`            | integer | The resolution (in Dots Per Inch) for the generated page views, at least `1`: a method setting `0` or less is refused when it loads. Defaults to `72`. | No       |
| `page_image_captions`       | boolean | If `true`, the OCR service may attempt to generate captions for the images found. *Note: This feature depends on the OCR provider.*        | No       |
| `render_js`                 | boolean | For web-page extraction: if `true`, the extraction backend renders JavaScript before fetching the page content. Defaults to `false`. *Note: Only honored by backends that support headless rendering.* | No       |
| `include_raw_html`          | boolean | For web-page extraction: if `true`, the extracted `Page` populates its `raw_html` field with the fetched page's HTML. Defaults to `false`. | No       |
| `model`                       | string  | The Extract model choice by name, setting, or preset to use (e.g., `"mistral-ocr"`, `"@default-extract-document"`). Defaults to the model specified in the global config. | No       |

### Page views need a PDF

Page views are drawn from a PDF, whatever the step's `model` reads, so a `Document` that holds a web page gives no page views. A Word, Excel or PowerPoint file gives them only when the runtime has a document converter and the step's model reads PDFs: the step then reads the file's PDF, for its page views and for its extraction alike, so both cover the same pages (see [Office File Conversion](../../../features/office-file-conversion.md)). An `Image` input is its own single page view, and refuses `page_views` when a method declares it.

A file known not to be a PDF, and that the runtime does not convert, is refused before anything is paid for: before the run starts when the step is certain to run, and at the step, before the extraction call, when a condition may skip it or the document comes from an earlier step. A step whose model reads no PDF, such as `linkup-fetch`, is refused before the run starts for a URL that declares a PDF or no type. Any other file of unknown format, usually a URL that declares no type, is opened as a PDF, and a file that does not open, or holds a page that cannot be drawn, fails the step with `input.file_unreadable`.

### Limits on page views and embedded images

A PDF declares the size of its pages and of the images it embeds, and the runtime sizes what it draws before drawing it, within the limits set under `[runtime.pdf_reading]`:

```toml
[runtime.pdf_reading]
max_page_view_pixels = 50_000_000
max_page_views_pixels = 2_000_000_000
max_page_views_pages = 5_000
max_embedded_image_pixels = 100_000_000
max_embedded_images_pixels = 2_000_000_000
```

- A page whose view at `page_views_dpi` would hold more than `max_page_view_pixels` pixels is drawn at the largest resolution within that limit, keeping its proportions.
- When the page views of one document would together hold more than `max_page_views_pixels` pixels, every page is drawn smaller by the same factor, the largest that keeps them within the limit once each side is rounded to whole pixels.
- A PDF with more pages than `max_page_views_pages`, or than `max_page_views_pixels` gives one pixel each, gets no page views: the step fails with `input.too_large`, naming the input, before any page is drawn.
- Each page view is drawn, encoded and freed before it is stored, and stored before the next page is drawn, so a long PDF holds at most one page bitmap in memory at a time, and none while it is stored.

When the extraction's model is the built-in `pypdfium2-extract-pdf`, it reads the embedded images page by page and stops once it holds `max_page_images` images. An image it would have to decode into more than `max_embedded_image_pixels` pixels is left out, and so is an image that would take the pixels decoded from one document past `max_embedded_images_pixels`, while a later, smaller image that still fits is decoded and kept; a warning is logged when any is left out. An embedded JPEG returned as it is decodes nothing and counts toward neither limit. A JPEG 2000 image is counted at the size it holds itself when that is larger than the one the PDF declares for it, with the pixels of each of its components when it has more of them than CMYK and a transparency, and is left out when that size cannot be read.

The defaults leave every ordinary document untouched. If you run the runtime yourself, raise them in your `.pipelex/pipelex.toml` for documents that need more.

### The process a PDF is read in

The runtime draws page views, and reads a PDF with `pypdfium2-extract-pdf`, in a process of its own that it starts for the document and that ends with it. A few pages are worked on at once, as many as the machine has processors but at least two and at most four, and the pages of other documents wait for their turn. A caller the runtime knows leaves at least one of these turns to the others. Twice as many documents may be open at once. One that waits more than a second for a page view to be stored is closed meanwhile, and opened again for its next page, so a slow storage neither holds up the other documents nor adds to the memory in use. Nothing needs to be set, and what is read does not depend on the process. Where no process can be started, as in an application frozen into one executable, the runtime reads the PDF itself, one page at a time.

If you run the runtime yourself, this is what you see when a PDF does not go well:

- **The machine or the container runs out of memory.** On Linux the kernel stops the process reading the PDF before it stops the runtime. The step fails with [`pipelex.deployment.work_out_of_memory`](../../../errors/pipelex/deployment/work_out_of_memory.md), an HTTP 503 that may be retried, and the runtime and its other runs go on. The kernel's log names a `python` process that it killed: `dmesg` shows it on the machine, and some container platforms report an out-of-memory kill in a container that keeps running. Some setups stop every process of a container or a service when one of them runs out of memory, so the runtime stops too and its runs end with it: Kubernetes does with cgroup v2 unless the kubelet sets `singleProcessOOMKill`, and systemd does unless the unit sets `OOMPolicy=continue`. If it happens often, give the runtime more memory, or have fewer documents read at once by running fewer methods together. On macOS and Windows the system decides which program it stops.
- **PDFium cannot read the document and ends the process.** The step fails with `input.file_unreadable`, as for any PDF that cannot be read.
- **A plugin caps the memory of the process, and the document needs more.** The step fails with `pipelex.deployment.work_refused`, with the plugin's reason and advice. See [Work Policy Plugins](../../../under-the-hood/work-policy-plugins.md#capping-the-memory-of-a-process).

### Example: Processing a PDF

This example defines a pipe that takes a PDF, extracts text and full-page images, and outputs them as a list of pages.

```toml
[concept]
ScannedDocument = "A document that has been scanned as a PDF"

[concept.ExtractedPages]
description = "A list of pages extracted from a document by OCR"
refines = "Page"

[pipe.extract_text_from_document]
type = "PipeExtract"
description = "Extract text from a scanned document"
inputs = { document = "ScannedDocument" }
output = "Page[]"
page_views = true
page_views_dpi = 200
```

The output of `PipeExtract` must be `Page[]`.

To use this pipe, first load a PDF into the `ScannedDocument` concept. After the pipe runs, the output contains a list of `PageContent` objects, where each object has the extracted text and a 200 DPI image of the corresponding page.

### Example: Extracting a Web Page

This example defines a pipe that extracts content from a web page URL.

```toml
[pipe.extract_web_article]
type        = "PipeExtract"
description = "Extract content from a web page"
inputs      = { article_url = "Document" }
output      = "Page[]"
model       = "@default-extract-web-page"
```

Pass a web URL as the `article_url` input when running the pipe. PipeExtract fetches the page and extracts its content into `Page` objects, following the same pattern as document extraction.

## Related Documentation

- [Generic document extraction](https://github.com/Pipelex/pipelex-cookbook/tree/main/methods/extract_generic) - A cookbook method that returns each page of any document as Markdown, including the text inside its images and diagrams
- [Invoice extraction](https://github.com/Pipelex/methods/tree/main/methods/invoice_extraction) - A method in the method library that extracts structured invoice data using both the OCR text and the page view
- [Document Extraction Feature](../../../features/document-extraction.md) - Overview of document extraction capabilities
