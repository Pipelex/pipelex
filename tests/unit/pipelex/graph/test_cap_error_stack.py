"""Unit tests for cap_error_stack: a failed pipe's stack trace keeps its innermost frames and its exception line."""

from pipelex.graph.graphspec import MAX_STACK_LENGTH, STACK_CUT_MARKER, cap_error_stack


class TestCapErrorStack:
    """A capped stack trace keeps where the error was raised and what was raised."""

    OUTER_FRAME = '  File "/app/pipelex/pipe_machinery/pipe_abstract.py", line 997, in _run_pipe_traced\n    return await self._run()\n'
    MIDDLE_FRAME = '  File "/app/pipelex/cogt/templating/template_rendering.py", line 24, in render_template\n    return await render(template)\n'
    RAISE_FRAME = '  File "/app/pipelex/tools/jinja2/jinja2_rendering.py", line 656, in render_jinja2_async\n    raise NotImplementedError(reason)\n'
    EXCEPTION_LINE = "NotImplementedError: the template filter is not supported"

    def _long_traceback(self) -> str:
        middle_frames = self.MIDDLE_FRAME * (MAX_STACK_LENGTH // len(self.MIDDLE_FRAME) + 5)
        return "Traceback (most recent call last):\n" + self.OUTER_FRAME + middle_frames + self.RAISE_FRAME + self.EXCEPTION_LINE

    def test_a_long_traceback_keeps_its_last_frame_and_its_exception_line(self) -> None:
        stack = self._long_traceback()
        assert len(stack) > MAX_STACK_LENGTH

        capped = cap_error_stack(stack=stack)

        assert capped is not None
        assert len(capped) == MAX_STACK_LENGTH
        assert capped.startswith(STACK_CUT_MARKER)
        assert capped.endswith(self.RAISE_FRAME + self.EXCEPTION_LINE)
        assert "Traceback (most recent call last):" not in capped
        assert self.OUTER_FRAME not in capped

    def test_the_kept_part_is_the_end_of_the_stack(self) -> None:
        stack = self._long_traceback()

        capped = cap_error_stack(stack=stack)

        assert capped is not None
        assert len(capped) == MAX_STACK_LENGTH
        assert capped == STACK_CUT_MARKER + stack[len(stack) - (MAX_STACK_LENGTH - len(STACK_CUT_MARKER)) :]

    def test_a_stack_within_the_cap_is_kept_as_it_is(self) -> None:
        stack = "Traceback (most recent call last):\n" + self.RAISE_FRAME + self.EXCEPTION_LINE
        exact = "S" * MAX_STACK_LENGTH

        assert cap_error_stack(stack=stack) == stack
        assert cap_error_stack(stack=exact) == exact
        assert cap_error_stack(stack=None) is None

    def test_capping_twice_changes_nothing(self) -> None:
        capped = cap_error_stack(stack=self._long_traceback())

        assert cap_error_stack(stack=capped) == capped
