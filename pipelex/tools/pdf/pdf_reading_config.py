from typing import Annotated

from pydantic import Field

from pipelex.system.configuration.config_model import ConfigModel


class PdfReadingConfig(ConfigModel):
    """`[runtime.pdf_reading]`: how many pages and pixels the runtime draws or decodes from a PDF.

    A PDF's pages and images declare their own dimensions, which a file of a few hundred bytes can make as large as it
    likes, so the runtime sizes what it draws before allocating it:

    - ``max_page_view_pixels`` is the most pixels one page view holds. A page that would be larger at the step's DPI is
      drawn at the largest scale within it, keeping its proportions.
    - ``max_page_views_pixels`` is the most pixels the page views of one document hold together. A document whose page
      views would hold more has every page drawn smaller by the same factor.
    - ``max_page_views_pages`` is the most pages a document may have for its page views to be drawn. A PDF with more
      pages is refused as ``input.too_large``, before any page is drawn.
    - ``max_embedded_image_pixels`` is the most pixels an embedded image may hold for a PDF extraction to decode it. A
      larger image is left out of the page's extracted images. An embedded JPEG the extraction keeps as it is decodes
      nothing, so it is not counted.
    - ``max_embedded_images_pixels`` is the most pixels a PDF extraction decodes from the embedded images of one
      document. The images past it are left out.
    """

    max_page_view_pixels: Annotated[int, Field(ge=1)]
    max_page_views_pixels: Annotated[int, Field(ge=1)]
    max_page_views_pages: Annotated[int, Field(ge=1)]
    max_embedded_image_pixels: Annotated[int, Field(ge=1)]
    max_embedded_images_pixels: Annotated[int, Field(ge=1)]
