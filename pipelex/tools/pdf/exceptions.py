from typing import Any, Self

from mthds.protocol.problem.registry import CoreCode
from typing_extensions import override

from pipelex.cogt.extract.extract_input import PAGE_VIEWS_FILE_ADVICE
from pipelex.cogt.inference.error_classification import UserAction, UserActionKind
from pipelex.system.exceptions import ToolError


class PdfDocumentUnreadableError(ToolError):
    """PDFium could not open a file it was asked to draw page views from, or could not draw one of its pages.

    Page views are drawn from a PDF, so a file of any other format lands here, as does a damaged or password-protected
    PDF. It is what catches a file whose format nothing established, a URL that declares no type above all, which run
    setup never fetches and so cannot refuse. The message quotes PDFium's own reason, which names neither a URL nor the
    file's content. The renderer does not know the input; the leaf that does names it with :meth:`with_input`.
    """

    error_code = CoreCode.INPUT_FILE_UNREADABLE
    user_action = UserAction(kind=UserActionKind.CHANGE_INPUT, detail=PAGE_VIEWS_FILE_ADVICE)

    def __init__(self, message: str):
        super().__init__(message)
        # The input the file came from, as a caller writes it, which the catch site that knows it gives.
        self.input_name: str | None = None

    def with_input(self, *, input_name: str) -> Self:
        """Name, where it is caught, the input whose file could not be read.

        Returns:
            This error, so that the catch site can re-raise it.
        """
        self.input_name = input_name
        return self

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"input": self.input_name, "file_type": "pdf", "reason": "pdf_load_failed"}


class PdfReadingStoppedError(PdfDocumentUnreadableError, RuntimeError):
    """The process reading a PDF ended before it was done, for a reason that is neither memory nor a refusal.

    PDFium could not survive the document, whatever was read from it: its text, its images or its page views. Also a
    ``RuntimeError``, as pypdfium2's own error for a document PDFium cannot open is, so an extraction reports both alike.
    """

    error_code = CoreCode.INPUT_FILE_UNREADABLE
    user_action = UserAction(
        kind=UserActionKind.CHANGE_INPUT, detail="Open the PDF in a PDF reader and save or export it again, then run the method with that file."
    )


class PdfTooManyPagesError(ToolError):
    """A PDF has more pages than the runtime draws page views of, ``[runtime.pdf_reading] max_page_views_pages``.

    Refused before any page is drawn, as ``input.too_large``, the input's fault: ``size`` is the document's page count and
    ``limit`` the most pages drawn. A count of pages is none of the units the code's ``unit`` takes, so the problem
    withholds ``unit`` and its sentences name the counts without one, as a ``PipeBatch`` refused for the width of its
    list does (``pipelex.errors.problem``). The renderer does not know the input; the leaf that does names it with
    :meth:`with_input`.
    """

    error_code = CoreCode.INPUT_TOO_LARGE
    user_action = UserAction(
        kind=UserActionKind.CHANGE_INPUT,
        detail="Split the PDF into documents with fewer pages, or raise [runtime.pdf_reading] max_page_views_pages if you run the runtime yourself.",
    )

    def __init__(self, message: str, *, limit: int, size: int):
        super().__init__(message)
        # The most pages a document may have for its page views to be drawn, and the pages this one has.
        self.limit = limit
        self.size = size
        # The input the file came from, as a caller writes it, which the catch site that knows it gives.
        self.input_name: str | None = None

    def with_input(self, *, input_name: str) -> Self:
        """Name, where it is caught, the input whose file has too many pages.

        Returns:
            This error, so that the catch site can re-raise it.
        """
        self.input_name = input_name
        return self

    @override
    def problem_params(self) -> dict[str, Any]:
        return {"input": self.input_name, "limit": self.limit, "size": self.size}
