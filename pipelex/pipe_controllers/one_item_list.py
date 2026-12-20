"""One value where a `PipeCondition` or a `PipeSequence` declares an open list: the controller gives a list of that one item.

The pipe of the outcome that ran, or the last step, gives one value, and what leaves the controller, its main stuff and the name
its caller stores the result under, is a real list. Both controllers wrap here, and the load accepts exactly what the run wraps,
since both ask `StuffSpec.fulfils_as_one_item`.
"""

from typing import TYPE_CHECKING, NamedTuple, NoReturn

from typing_extensions import Self

from pipelex.core.memory.absence import AbsenceRecord
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.graph.graph_tracer_manager import GraphTracerManager
from pipelex.pipe_controllers.returned_multiplicity import is_list_of_values, raise_undeclared_multiplicity, raise_unhonoured_request
from pipelex.pipe_run.pipe_run_params import PipeRunParams, output_multiplicity_to_apply

if TYPE_CHECKING:
    from pipelex.core.memory.working_memory import WorkingMemory
    from pipelex.core.stuffs.stuff import Stuff
    from pipelex.core.stuffs.stuff_content import StuffContent
    from pipelex.pipe_machinery.pipe_abstract import PipeAbstract
    from pipelex.system.job_metadata import JobMetadata


class OneItemListWrap(NamedTuple):
    """The wrap one run of a controller owes, decided from the declarations before the pipe giving the value runs.

    Attributes:
        controller: The condition or the sequence declaring the list.
        giving_pipe: The outcome's or the last step's pipe, or None for a binding step, which refuses by itself a value whose
            shape contradicts the one it derives.
        is_list_asked: Whether the giving pipe is asked for several outputs by the controller's own caller. It returns a list when
            it honours the request, such as a `PipeLLM`, and one value when it cannot, such as a `PipeCompose`.
        asked_count: The count the controller's caller asks for, if any, which a list of one item does not fulfil.
        pipe_run_params: The controller's run params.
        final_stuff_code: The code the controller's caller gives its result. Kept apart from the run params, which a pipe run with
            them may change.
    """

    controller: "PipeAbstract"
    giving_pipe: "PipeAbstract | None"
    is_list_asked: bool
    asked_count: int | None
    pipe_run_params: PipeRunParams
    final_stuff_code: str | None

    @classmethod
    def make_if_owed(
        cls,
        *,
        controller: "PipeAbstract",
        giving_pipe: "PipeAbstract | None",
        given_spec: StuffSpec,
        is_request_passed_on: bool,
        pipe_run_params: PipeRunParams,
    ) -> Self | None:
        """The wrap this run owes, or None when the controller gives what it is given.

        Args:
            controller: The condition or the sequence, about to run what gives its result.
            giving_pipe: The pipe giving it, None for a binding step.
            given_spec: What is given as the run resolves it: the outcome pipe's output, the last step's result, its `nb_output`
                or `multiple_output` counted in, or what the binding derives.
            is_request_passed_on: Whether the count the controller's caller asks for reaches the giving pipe. A last step with a
                count of its own asks for that one instead, and a binding is asked for none.
            pipe_run_params: The controller's run params. A caller asking for a single output makes the controller single, so it
                wraps nothing.
        """
        if not given_spec.fulfils_as_one_item(list_spec=controller.output):
            return None
        asked_multiplicity = pipe_run_params.output_multiplicity
        resolution = output_multiplicity_to_apply(base_multiplicity=controller.output.multiplicity, override_multiplicity=asked_multiplicity)
        if not resolution.is_multiple_outputs_enabled:
            return None
        return cls(
            controller=controller,
            giving_pipe=giving_pipe,
            is_list_asked=is_request_passed_on and asked_multiplicity is not None,
            asked_count=resolution.specific_output_count,
            pipe_run_params=pipe_run_params,
            final_stuff_code=pipe_run_params.final_stuff_code,
        )

    def giving_run_params(self) -> PipeRunParams:
        """The run params to run the giving pipe with.

        The code the caller gives the controller's result is the list's, so the giving pipe makes a code of its own, unless it is
        asked for a list, which is then the result itself.
        """
        if self.is_list_asked:
            return self.pipe_run_params
        return self.pipe_run_params.model_copy(update={"final_stuff_code": None})

    def apply(self, *, working_memory: "WorkingMemory", output_name: str | None, job_metadata: "JobMetadata") -> bool:
        """Put a list of the one value given in its place, as the main stuff and under the name the caller stores the result under.

        Args:
            working_memory: The memory the giving pipe left, its result the main stuff.
            output_name: The name the controller's caller stores its result under, if any.
            job_metadata: The controller's job metadata, whose trace context names its graph node.

        Returns:
            Whether the value was wrapped: an absent one leaves nothing to wrap, and a list the caller asked for is the result.

        Raises:
            PipeRouterError: The giving pipe returned a list, which neither its declaration nor the caller asks for, or the caller
                asks for a count and one value was given.
        """
        given_stuff = working_memory.resolve_main_stuff()
        if isinstance(given_stuff, AbsenceRecord):
            return False
        if self.giving_pipe is not None and is_list_of_values(stuff=given_stuff):
            if self.is_list_asked:
                return False
            self._refuse_returned_list(giving_pipe=self.giving_pipe)
        if self.asked_count is not None:
            # What reads the result expects that count, which a list of one would not give it.
            raise_unhonoured_request(
                asked_multiplicity=self.asked_count,
                asked_pipe=self.controller,
                giving_pipe=self.giving_pipe if self.is_list_asked else None,
                pipe_run_params=self.pipe_run_params,
            )
        items: list[StuffContent] = [given_stuff.content]
        content: ListContent[StuffContent] = ListContent(items=items)
        # A value asked for as a list and given as one value took the caller's code with it, so the list then makes its own.
        list_code = None if given_stuff.stuff_code == self.final_stuff_code else self.final_stuff_code
        list_stuff = StuffFactory.make_stuff(concept=given_stuff.concept, content=content, name=output_name, code=list_code)
        self._trace(list_stuff=list_stuff, item_stuff=given_stuff, job_metadata=job_metadata)
        if output_name:
            working_memory.remove_alias(alias=output_name)
        working_memory.set_new_main_stuff(stuff=list_stuff, name=output_name)
        return True

    def _refuse_returned_list(self, *, giving_pipe: "PipeAbstract") -> NoReturn:
        pipe_code = giving_pipe.code
        declared_ref = giving_pipe.output.to_bundle_representation(relative_to_domain=giving_pipe.domain_code)
        list_ref = StuffSpec(concept=giving_pipe.output.concept, multiplicity=True).to_bundle_representation(
            relative_to_domain=giving_pipe.domain_code
        )
        msg = (
            f"Pipe '{pipe_code}' declares its output as '{declared_ref}', a single value, but its run for '{self.controller.code}' "
            f"returned a list. Declare its output as '{list_ref}', as must the inner pipe or the function's return type that gives it, or "
            "make it return a single value."
        )
        raise_undeclared_multiplicity(message=msg, returning_pipe_code=pipe_code, is_list_declared=False, pipe_run_params=self.pipe_run_params)

    def _trace(self, *, list_stuff: "Stuff", item_stuff: "Stuff", job_metadata: "JobMetadata") -> None:
        """Record the list in the run's graph as a batch records the one it gathers: an edge leads from the item to the list, which
        the controller produces, so that what reads the list is drawn after the pipe that gave the item.
        """
        trace_context = job_metadata.trace_context
        # The item is recorded already, so the list holding it does not count it a second time.
        if (graph_values := GraphTracerManager.graph_values_recorded_under(trace_context=trace_context)) is not None:
            graph_values.admit_gathering(stuff=list_stuff, gathered=[item_stuff.content])
        tracer_manager = GraphTracerManager.get_instance()
        if trace_context is None or tracer_manager is None:
            return
        tracer_manager.register_batch_aggregation(
            lookup_key=trace_context.lookup_key,
            output_list_stuff_code=list_stuff.stuff_code,
            item_stuff_code=item_stuff.stuff_code,
            item_index=0,
            batch_controller_node_id=trace_context.parent_node_id,
        )
