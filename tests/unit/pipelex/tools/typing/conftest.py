"""The clean-up shared by the test modules that import Python files they write."""

import sys
from collections.abc import Iterator

import pytest


@pytest.fixture
def cleanup_sys_modules() -> Iterator[None]:
    """Remove from `sys.modules`, after the test, the test modules it imported by file."""
    yield
    modules_to_remove = [name for name in sys.modules if "test_module_" in name or name == "test_module"]
    for module_name in modules_to_remove:
        del sys.modules[module_name]
