from typing import Annotated

from pydantic import Field

from pipelex.system.configuration.config_model import ConfigModel


class DocGenLimitsConfig(ConfigModel):
    """`[runtime.doc_gen_limits]`: how large a document a `PipeDocGen` step lays out and prints, and how long its reads may take.

    A run's inputs decide how large the auto-layout of a step with no template grows, and a value a method reaches by
    several fields is laid out once for each of them, so the layout is measured as it is built and refused as
    ``input.too_large``, naming the input it was laying out, once it passes either bound:

    - ``max_layout_cells`` is the most cells the layout may hold: two for each field of a grid (its label and its
      value), one for each cell of a table, its header row included, one for each paragraph, heading, Markdown text and
      image, and one for each cell of a Markdown table, counted as wide as its header row, which is how the parser pads
      a short row.
    - ``max_layout_text_bytes`` is the most bytes of text, in UTF-8, the layout may hold: its labels, its values, its
      paragraphs, its Markdown and its image URLs, each counted wherever it is laid out.

    The built-in PDF engine reads the images of a document before it prints and refuses, as
    ``pipelex.docgen.content_unprintable`` with the reason ``image_too_large``, an image whose header declares more than
    ``max_image_pixels`` pixels, before decoding it, and a document whose images declare more than
    ``max_document_image_pixels`` pixels in all, each image counted once whatever number of times it is printed. An
    image whose longer side is past ``max_image_side_pixels`` is scaled down to it before it is embedded: it prints at
    the same size on the page, at a lower resolution. The bytes decoding and scaling an image take, counted in the
    bytes a pixel of its mode takes, are held from one budget the images of prints running at once share, what the
    largest ordinary image ``max_image_pixels`` admits takes, a square RGBA PNG: an image taking more decodes alone,
    and one taking more than twice the budget is refused the same way. So is a document whose
    images, as the PDF stores them, would take more than twice the budget to save. ``max_markdown_characters`` is about the most characters of
    Markdown the engine converts for one document, its texts taken together and each cell of their tables counted as
    a character; past it the print fails as ``input.too_large``.

    ``print_reads_timeout_seconds`` is how long the reads of one print's images may take together, such as images
    fetched over https, each read also bounded on its own; past it the print fails as ``pipelex.docgen.print_timeout``.
    The document's template is read before and is not counted.
    """

    max_layout_cells: Annotated[int, Field(ge=1)]
    max_layout_text_bytes: Annotated[int, Field(ge=1)]
    max_image_pixels: Annotated[int, Field(ge=1)]
    max_document_image_pixels: Annotated[int, Field(ge=1)]
    max_image_side_pixels: Annotated[int, Field(ge=1)]
    max_markdown_characters: Annotated[int, Field(ge=1)]
    print_reads_timeout_seconds: Annotated[float, Field(gt=0)]
