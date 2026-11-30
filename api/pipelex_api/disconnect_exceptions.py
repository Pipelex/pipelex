"""The exception a request's work is replaced with when its client disconnects before the answer is ready.

It is not a `PipelexError`, unlike the classes of `pipelex_api.exceptions`: it answers no problem, since nobody is left
to read one, and it names no fault of anyone. `pipelex_api.exception_handlers.handle_client_left` answers it with an
empty response the server never sends and records it once.
"""


class ClientLeftError(Exception):
    """The client of a request disconnected before its work was done, so the work was abandoned and its result dropped."""

    def __init__(self) -> None:
        super().__init__("The client disconnected before the answer was ready")
