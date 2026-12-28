"""A `__pycache__` file Python would run in place of a module's source, as a package can ship one."""

import importlib.util
import py_compile
from pathlib import Path


def write_unchecked_cached_module(*, source_path: Path, cached_source: str) -> None:
    """Write beside `source_path` a cached file compiled from `cached_source`, marked as never compared to the source."""
    other_source_path = source_path.with_suffix(".txt")
    other_source_path.write_text(cached_source, encoding="utf-8")
    py_compile.compile(
        str(other_source_path),
        cfile=importlib.util.cache_from_source(str(source_path)),
        dfile=str(source_path),
        doraise=True,
        invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH,
    )
    other_source_path.unlink()
