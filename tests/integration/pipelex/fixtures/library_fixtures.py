"""Library-related fixtures for integration tests."""

from collections.abc import Iterator

import pytest

from pipelex.interpreter_hub import clear_current_library, get_current_library_id_or_none, get_library_manager, set_current_library


@pytest.fixture
def restore_current_library() -> Iterator[None]:
    """Tear down the library a test leaves open and current, and restore the one it started in.

    Several callables hand teardown to a caller a test does not run: `validate_bundle` leaves its validation library open
    on success, which is what lets the advisory lints resolve pipes, a refused validation may leave one too, and a CLI
    command's own code leaves the library it loaded current for the command that owns `Pipelex` teardown. Called directly,
    or with their teardown patched out, they leak into whatever test runs next.
    """
    outer_library_id = get_current_library_id_or_none()
    yield
    current_library_id = get_current_library_id_or_none()
    if current_library_id is not None and current_library_id != outer_library_id:
        get_library_manager().teardown(library_id=current_library_id)
    if outer_library_id is not None:
        set_current_library(library_id=outer_library_id)
    else:
        clear_current_library()
