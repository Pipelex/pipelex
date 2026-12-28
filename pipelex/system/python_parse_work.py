"""What one piece of work has parsed of the Python a method ships, stated to the work policy before each file with that file's own size.

Parsing a source builds its syntax tree, which holds many times the memory of the text. The checks that read a method's
Python without running it, the scan for structure classes, the syntax check of a method's tree and the check of the
functions its `PipeFunc` steps name, each count what they parse with one `PythonParseWork`.
"""

from pipelex.system.work_policy import WorkMeasure, WorkPlace, check_work, is_work_policy_askable


class PythonParseWork:
    """The files one piece of work has parsed so far, and their size."""

    def __init__(self) -> None:
        self._byte_count = 0
        self._file_count = 0

    def before_parse(self, *, source: str) -> None:
        """Say that this source is about to be parsed.

        Raises:
            WorkRefusedError: The work policy refuses this source, or the Python the work parses in all with it.
        """
        if not is_work_policy_askable():
            return
        self._file_count += 1
        file_bytes = len(source) if source.isascii() else len(source.encode("utf-8", errors="surrogatepass"))
        self._byte_count += file_bytes
        check_work(
            place=WorkPlace.PYTHON_PARSE,
            amounts={WorkMeasure.BYTES: self._byte_count, WorkMeasure.ITEMS: self._file_count, WorkMeasure.ITEM_BYTES: file_bytes},
        )
