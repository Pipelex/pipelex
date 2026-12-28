"""Unit tests for cap_error_stack: a failed pipe's stack trace keeps where its errors were raised and what was raised."""

from pipelex.graph.graphspec import CHAIN_CUT_MARKER, MAX_STACK_LENGTH, MESSAGE_CUT_MARKER, STACK_CUT_MARKER, cap_error_stack

TRACEBACK_HEADER = "Traceback (most recent call last):\n"
CAUSE_SEPARATOR = "\nThe above exception was the direct cause of the following exception:\n\n"
CONTEXT_SEPARATOR = "\nDuring handling of the above exception, another exception occurred:\n\n"


def _frame(*, index: int, function: str) -> str:
    return f'  File "/app/pipelex/pipe_controllers/module_{index}.py", line {index}, in {function}\n    await self.{function}()\n'


def _section(*, frame_count: int, function: str, raise_frame: str, exception_line: str) -> str:
    """One exception's traceback, as Python's traceback module prints it."""
    frames = "".join(_frame(index=index, function=function) for index in range(frame_count))
    return TRACEBACK_HEADER + frames + raise_frame + exception_line


class TestCapErrorStack:
    """A capped stack trace keeps where the error was raised and what was raised."""

    OUTER_FRAME = '  File "/app/pipelex/pipe_machinery/pipe_abstract.py", line 997, in _run_pipe_traced\n    return await self._run()\n'
    RAISE_FRAME = '  File "/app/pipelex/tools/jinja2/jinja2_rendering.py", line 656, in render_jinja2_async\n    raise NotImplementedError(reason)\n'
    EXCEPTION_LINE = "NotImplementedError: the template filter is not supported\n"
    ROUTER_RAISE_FRAME = (
        '  File "/app/pipelex/pipe_run/pipe_router_protocol.py", line 98, in run\n    raise PipeRouterError.make_located(failure) from failure\n'
    )
    ROUTER_EXCEPTION_LINE = "pipelex.pipe_run.exceptions.PipeRouterError: pipe 'compose_report' failed\n"

    def _long_traceback(self) -> str:
        frame_count = MAX_STACK_LENGTH // len(_frame(index=0, function="render_template")) + 5
        middle_frames = "".join(_frame(index=index, function="render_template") for index in range(frame_count))
        return TRACEBACK_HEADER + self.OUTER_FRAME + middle_frames + self.RAISE_FRAME + self.EXCEPTION_LINE

    def test_a_long_traceback_keeps_its_last_frame_and_its_exception_line(self) -> None:
        stack = self._long_traceback()
        assert len(stack) > MAX_STACK_LENGTH

        capped = cap_error_stack(stack=stack)

        assert capped is not None
        assert len(capped) <= MAX_STACK_LENGTH
        # The kept frames start at a whole frame, right behind the marker.
        assert capped.startswith(STACK_CUT_MARKER + '  File "')
        assert capped.endswith(self.RAISE_FRAME + self.EXCEPTION_LINE)
        assert TRACEBACK_HEADER not in capped
        assert self.OUTER_FRAME not in capped
        # Capping twice changes nothing.
        assert cap_error_stack(stack=capped) == capped

    def test_a_stack_within_the_cap_is_kept_as_it_is(self) -> None:
        stack = TRACEBACK_HEADER + self.RAISE_FRAME + self.EXCEPTION_LINE
        exact = "S" * MAX_STACK_LENGTH

        assert cap_error_stack(stack=stack) == stack
        assert cap_error_stack(stack=exact) == exact
        assert cap_error_stack(stack=None) is None

    def test_a_chain_keeps_its_root_cause_where_the_wrapper_alone_fills_the_cap(self) -> None:
        """An outer pipe's stack prints the root cause first, then the router's wrapper, whose frames alone pass the cap."""
        root_cause = _section(frame_count=4, function="render_template", raise_frame=self.RAISE_FRAME, exception_line=self.EXCEPTION_LINE)
        wrapper = _section(frame_count=40, function="live_run_pipe", raise_frame=self.ROUTER_RAISE_FRAME, exception_line=self.ROUTER_EXCEPTION_LINE)
        assert len(wrapper) > MAX_STACK_LENGTH
        stack = root_cause + CAUSE_SEPARATOR + wrapper

        capped = cap_error_stack(stack=stack)

        assert capped is not None
        assert len(capped) <= MAX_STACK_LENGTH
        assert capped.startswith(root_cause + CAUSE_SEPARATOR + STACK_CUT_MARKER)
        assert capped.endswith(self.ROUTER_RAISE_FRAME + self.ROUTER_EXCEPTION_LINE)
        assert cap_error_stack(stack=capped) == capped

    def test_a_chain_drops_its_middle_exceptions_before_its_ends(self) -> None:
        root_cause = _section(frame_count=3, function="render_template", raise_frame=self.RAISE_FRAME, exception_line=self.EXCEPTION_LINE)
        middles = [
            _section(
                frame_count=2,
                function="run_controller",
                raise_frame=self.ROUTER_RAISE_FRAME,
                exception_line=f"pipelex.pipe_run.exceptions.PipeRunError: step {index} failed\n",
            )
            for index in range(8)
        ]
        last = _section(frame_count=3, function="live_run_pipe", raise_frame=self.ROUTER_RAISE_FRAME, exception_line=self.ROUTER_EXCEPTION_LINE)
        stack = CAUSE_SEPARATOR.join([root_cause, *middles, last])
        assert len(stack) > MAX_STACK_LENGTH

        capped = cap_error_stack(stack=stack)

        assert capped is not None
        assert len(capped) <= MAX_STACK_LENGTH
        assert capped.startswith(root_cause + CHAIN_CUT_MARKER)
        assert capped.endswith(CAUSE_SEPARATOR + last)
        # The middle exceptions it keeps are the ones nearest the last, whole.
        assert middles[-1] in capped
        assert middles[0] not in capped

    def test_both_ends_of_a_long_chain_keep_their_raise_frames(self) -> None:
        root_cause = _section(frame_count=40, function="render_template", raise_frame=self.RAISE_FRAME, exception_line=self.EXCEPTION_LINE)
        last = _section(frame_count=40, function="live_run_pipe", raise_frame=self.ROUTER_RAISE_FRAME, exception_line=self.ROUTER_EXCEPTION_LINE)
        stack = root_cause + CAUSE_SEPARATOR + last

        capped = cap_error_stack(stack=stack)

        assert capped is not None
        assert len(capped) <= MAX_STACK_LENGTH
        root_part, last_part = capped.split(CAUSE_SEPARATOR)
        assert root_part.startswith(STACK_CUT_MARKER)
        assert root_part.endswith(self.RAISE_FRAME + self.EXCEPTION_LINE)
        assert last_part.startswith(STACK_CUT_MARKER)
        assert last_part.endswith(self.ROUTER_RAISE_FRAME + self.ROUTER_EXCEPTION_LINE)

    def test_a_long_message_leaves_room_for_the_raise_frame_and_the_exception_class(self) -> None:
        message = "pydantic_core._pydantic_core.ValidationError: 40 validation errors for Invoice\n" + "".join(
            f"lines.{index}.quantity\n  Input should be a valid integer [type=int_parsing, input_value='many', input_type=str]\n"
            for index in range(40)
        )
        raise_frame = (
            '  File "/app/pipelex/cogt/llm/structured_output.py", line 88, in parse_structured_output\n    return model.model_validate(data)\n'
        )
        stack = _section(frame_count=10, function="parse_structured_output", raise_frame=raise_frame, exception_line=message)
        assert len(message) > MAX_STACK_LENGTH

        capped = cap_error_stack(stack=stack)

        assert capped is not None
        assert len(capped) <= MAX_STACK_LENGTH
        assert capped.endswith(MESSAGE_CUT_MARKER)
        assert raise_frame + "pydantic_core._pydantic_core.ValidationError: 40 validation errors for Invoice\n" in capped

    def test_a_long_root_cause_beside_a_short_last_exception_takes_the_room_the_last_leaves(self) -> None:
        root_cause = _section(frame_count=40, function="render_template", raise_frame=self.RAISE_FRAME, exception_line=self.EXCEPTION_LINE)
        last = _section(frame_count=1, function="live_run_pipe", raise_frame=self.ROUTER_RAISE_FRAME, exception_line=self.ROUTER_EXCEPTION_LINE)
        stack = root_cause + CAUSE_SEPARATOR + last

        capped = cap_error_stack(stack=stack)

        assert capped is not None
        assert len(capped) <= MAX_STACK_LENGTH
        root_part, last_part = capped.split(CAUSE_SEPARATOR)
        assert root_part.startswith(STACK_CUT_MARKER)
        assert root_part.endswith(self.RAISE_FRAME + self.EXCEPTION_LINE)
        assert last_part == last
        assert len(root_part) > MAX_STACK_LENGTH // 2

    def test_a_cause_with_no_traceback_keeps_its_exception_class(self) -> None:
        """A cause rebuilt from a remote failure, as Temporal rebuilds one, was never raised: it prints no frame."""
        remote_cause = "temporalio.exceptions.ApplicationError: the structured output is invalid: " + "missing field; " * 200 + "\n"
        last = _section(frame_count=15, function="execute_activity", raise_frame=self.ROUTER_RAISE_FRAME, exception_line=self.ROUTER_EXCEPTION_LINE)
        stack = remote_cause + CAUSE_SEPARATOR + last
        assert len(stack) > MAX_STACK_LENGTH

        capped = cap_error_stack(stack=stack)

        assert capped is not None
        assert len(capped) <= MAX_STACK_LENGTH
        root_part, last_part = capped.split(CAUSE_SEPARATOR)
        assert root_part.startswith("temporalio.exceptions.ApplicationError: the structured output is invalid: ")
        assert root_part.endswith(MESSAGE_CUT_MARKER)
        assert STACK_CUT_MARKER not in root_part
        assert last_part.endswith(self.ROUTER_RAISE_FRAME + self.ROUTER_EXCEPTION_LINE)

    def test_a_traceback_quoted_in_a_message_stays_in_the_message(self) -> None:
        """A message quoting a child process's traceback never passes for the frames of the exception that carries it."""
        child_traceback = _section(frame_count=25, function="child_step", raise_frame=self.RAISE_FRAME, exception_line="KeyError: 'boom'\n")
        message = "pipelex.tools.ToolFailedError: the helper script exited with code 1:\n" + child_traceback
        raise_frame = '  File "/app/pipelex/pipe_operators/func/runner.py", line 42, in runner_raise\n    raise ToolFailedError(message)\n'
        stack = _section(frame_count=10, function="run_helper", raise_frame=raise_frame, exception_line=message)
        assert len(stack) > MAX_STACK_LENGTH

        capped = cap_error_stack(stack=stack)

        assert capped is not None
        assert len(capped) <= MAX_STACK_LENGTH
        assert raise_frame + "pipelex.tools.ToolFailedError: the helper script exited with code 1:\n" in capped
        assert capped.endswith(MESSAGE_CUT_MARKER)

    def test_a_very_long_chain_keeps_its_root_cause_and_its_last_exceptions(self) -> None:
        """A chain of tens of thousands of exceptions, of both kinds of link, keeps as many of the last ones as fit, whole."""
        root_cause = "KeyError: 'total'\n"
        links = [
            (CAUSE_SEPARATOR if index % 3 else CONTEXT_SEPARATOR) + (f"pipelex.StepError: step {index} failed\n" if index % 5 else "")
            for index in range(50_000)
        ]

        capped = cap_error_stack(stack=root_cause + "".join(links))

        assert capped is not None
        assert capped.startswith(root_cause + CHAIN_CUT_MARKER)
        kept_chain = capped.removeprefix(root_cause + CHAIN_CUT_MARKER)
        kept_count = kept_chain.count(CAUSE_SEPARATOR) + kept_chain.count(CONTEXT_SEPARATOR)
        assert kept_count > 1
        assert kept_chain == "".join(links[-kept_count:])
        assert len(capped) <= MAX_STACK_LENGTH < len(capped) + len(links[-kept_count - 1])
        assert cap_error_stack(stack=capped) == capped
