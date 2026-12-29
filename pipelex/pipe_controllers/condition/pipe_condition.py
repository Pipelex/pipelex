from typing import TYPE_CHECKING, Any, Literal

from mthds.protocol.problem.registry import CoreCode, MethodOptionalUnhandledSite, MethodOutputMultiplicityMismatchExpected
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr
from typing_extensions import override

from pipelex.cogt.templating.template_preprocessor import rewrite_template_sigils
from pipelex.cogt.templating.template_rendering import render_template
from pipelex.core.concepts.choice_options import PresentationWords
from pipelex.core.concepts.concept import Concept
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.absence import AbsenceKind, AbsenceRecord
from pipelex.core.memory.working_memory import MAIN_STUFF_NAME, WorkingMemory
from pipelex.core.pipes.exceptions import PIPE_OUTPUT_NAME, PipeRunError, PipeValidationError
from pipelex.core.pipes.inputs.input_stuff_specs import InputStuffSpecs
from pipelex.core.pipes.inputs.input_stuff_specs_factory import InputStuffSpecsFactory
from pipelex.core.pipes.pipe_output import PipeOutput
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.core.pipes.variable_multiplicity import (
    AuthoredPresence,
    VariableMultiplicity,
    is_multiplicity_compatible,
    multiplicity_kind,
    normalize_variable_multiplicity,
)
from pipelex.core.stuffs.stuff import Stuff
from pipelex.graph.condition_output_merge import ConditionOutputMerge, ConditionOutputTyping
from pipelex.graph.graph_tracer_manager import GraphTracerManager
from pipelex.interpreter_hub import get_native_concept, get_optional_pipe, get_pipe_router, get_required_pipe
from pipelex.kernel.stored_value_ops import load_stored_values_read_from_memory
from pipelex.pipe_controllers.absence_taint import (
    ConditionTaintAnalysis,
    ForceConsumptionInfo,
    LiftableStepInfo,
    TaintTriggerScan,
    absent_input_taints,
    asked_single_output_taint,
    is_plural_step_result,
    optional_input_taints,
    scan_taint_triggers,
)
from pipelex.pipe_controllers.condition.pipe_condition_blueprint import ConditionExpressionField, describe_expression_parse_failure
from pipelex.pipe_controllers.condition.special_outcome import SpecialOutcome
from pipelex.pipe_controllers.controller_walk_memo import ControllerWalkMemo, copy_of_needed_inputs, current_library_state, memo_for_walk
from pipelex.pipe_controllers.failed_items_refusal import make_failed_items_refusal
from pipelex.pipe_controllers.one_item_list import OneItemListWrap, drop_request_already_met
from pipelex.pipe_controllers.pipe_controller import PipeController
from pipelex.pipe_controllers.returned_multiplicity import is_request_comparable, refuse_unhonoured_request
from pipelex.pipe_machinery.memory_writes import (
    AlternativeWrites,
    MemoryWrite,
    SlotTaint,
    merge_alternative_writes,
    size_of_writes,
    write_after_lift,
    writes_after_tolerated_failure,
)
from pipelex.pipe_machinery.pipe_abstract import PipeAbstract
from pipelex.pipe_machinery.template_guard_lint import lint_authored_template
from pipelex.pipe_run.pipe_job_factory import PipeJobFactory
from pipelex.pipe_run.pipe_run_params import PipeRunParams, output_multiplicity_to_apply
from pipelex.system.invocation_path import DEFAULT_OUTCOME_SEGMENT, outcome_segment
from pipelex.system.job_metadata import JobMetadata
from pipelex.tools.jinja2.exceptions import Jinja2DetectVariablesError, Jinja2TemplateInvalidError
from pipelex.tools.jinja2.jinja2_rendering import locating_template_refusal
from pipelex.tools.jinja2.jinja2_required_variables import parse_jinja2_read_paths
from pipelex.tools.jinja2.template_category import TemplateCategory
from pipelex.tools.misc.string_utils import get_root_from_dotted_path
from pipelex.validation_error_types import PipeValidationErrorType

if TYPE_CHECKING:
    from pipelex.libraries.library_crate import LibraryCrate

ConditionOutcomeMap = dict[str, str | SpecialOutcome]


class DryRunOutcomeSlot(BaseModel):
    """What one outcome of a dry-run condition left in the condition's slot, beside what it declares.

    Attributes:
        declared_concept: The concept code the outcome pipe declares as its output.
        declared_list: Whether the outcome is declared to leave a list: its pipe declares one, or the condition wraps its one value.
        stuff: The stuff the outcome left in the slot, its value wrapped where the condition wraps it, or None where it resolved the
            slot absent.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    declared_concept: str
    declared_list: bool
    stuff: Stuff | None

    @property
    def declared_typing(self) -> tuple[str, bool]:
        return (self.declared_concept, self.declared_list)

    @property
    def written_typing(self) -> tuple[str, bool] | None:
        if self.stuff is None:
            return None
        return (self.stuff.concept.code, self.stuff.is_list)


class PipeCondition(PipeController):
    type: Literal["PipeCondition"] = "PipeCondition"
    expression: str
    # The field the bundle wrote the expression in, which a refusal of the expression is located on and names.
    expression_field: ConditionExpressionField
    outcome_map: ConditionOutcomeMap
    default_outcome: str | SpecialOutcome
    # The words an outcome table gives people, keyed like `outcome_map` (spec: mthds-format.md, "Outcome Labels"): a run
    # view shows the outcome taken by its label. Only outcomes written as tables have an entry.
    outcome_words: dict[str, PresentationWords] = Field(default_factory=dict)
    default_outcome_words: PresentationWords | None = None
    add_alias_from_expression_to: str | None = None
    # What the condition derived by walking its outcomes, kept for the state of the libraries it was derived in
    # (`ControllerWalkMemo`). An empty memo until the condition derives something, never `None`: pydantic compares private
    # attributes, and every memo equals every other, so what the condition derived never changes what it equals.
    _walk_memo: ControllerWalkMemo = PrivateAttr(default_factory=ControllerWalkMemo)

    def _current_walk_memo(self) -> ControllerWalkMemo:
        """The memo of what this condition derived from the current pipe and concept libraries, a fresh one once either changed."""
        library_state = current_library_state()
        memo = self._walk_memo
        if not memo.is_valid_for(owner=self, library_state=library_state):
            memo = ControllerWalkMemo.make_for(owner=self, library_state=library_state)
            self._walk_memo = memo
        return memo

    @property
    def expression_read_paths(self) -> frozenset[str]:
        """The dotted paths the expression reads through, parsed from the sigil-rewritten source it renders from.

        Its roots are the inputs the expression requires, and the paths themselves say which stored values a run must
        load before it renders (`detect_jinja2_read_paths`). The parse is cached by source (`parse_jinja2_read_paths`),
        never on this pipe, which crosses a host boundary inside a pipe job.

        Raises:
            Jinja2DetectVariablesError: The expression does not parse. Nothing is cached then, so each read raises again.
        """
        return parse_jinja2_read_paths(
            template_category=TemplateCategory.EXPRESSION,
            template_source=rewrite_template_sigils(self.expression),
        )

    @override
    def chosen_outcomes(self) -> set[str] | None:
        """Every outcome, the default included and a special outcome such as `continue` kept: the run chooses one of them."""
        outcomes = set(self.outcome_map.values())
        if self.default_outcome:
            outcomes.add(self.default_outcome)
        return outcomes

    @override
    def pipe_dependencies(self) -> set[str]:
        codes = set(self.outcome_map.values())
        if self.default_outcome:
            codes.add(self.default_outcome)
        return codes - set(SpecialOutcome.value_list())

    @override
    def required_variables(self, *, visited_pipes: set[str] | None = None) -> set[str]:
        """The variables the condition's expression and its outcomes read.

        An outcome that is itself a condition is walked with the conditions already entered (`visited_pipes`), so a loop made
        only of conditions, which the library accepts when one of them has a way out, stops where it comes back to a
        condition it is inside of rather than recursing without end; that condition's variables are already counted.
        """
        if visited_pipes is None:
            visited_pipes = set()
        if self.visit_key in visited_pipes:
            return set()
        memo = memo_for_walk(pipe=self, memo=self._current_walk_memo(), visited_pipes=visited_pipes)
        if memo.required_variables is not None:
            return set(memo.required_variables)
        visited_pipes_with_current = {*memo.stopping_keys, self.visit_key}
        required_variables: set[str] = set()

        # Variables from the expression/expression_template
        required_variables.update(get_root_from_dotted_path(path) for path in self.expression_read_paths)

        # Variables from the outcomes map and default_outcome
        for pipe_code in self.pipe_dependencies():
            outcome_pipe = get_required_pipe(pipe_code=pipe_code, referring_pipe_code=self.code)
            if isinstance(outcome_pipe, PipeCondition):
                outcome_variables = outcome_pipe.required_variables(visited_pipes=visited_pipes_with_current)
            else:
                outcome_variables = outcome_pipe.required_variables()
            memo.count_steps(nb_steps=1 + len(outcome_variables))
            required_variables.update(outcome_variables)

        # Exclude internal variables starting with `_`
        public_variables = {var for var in required_variables if not var.startswith("_")}
        memo.required_variables = frozenset(public_variables)
        return public_variables

    @override
    def memory_writes(self, *, visited_pipes: set[str] | None = None) -> dict[str, MemoryWrite]:
        """What the outcome it runs stores besides its result: the chosen outcome runs on the caller's memory.

        The outcomes are merged as alternatives (`merge_alternative_writes`): a name is always written only if every outcome
        that can run stores it, may hold an absence if any outcome may leave one, and keeps a spec only if every outcome
        storing it stores the same one, recording otherwise which outcome stores which spec, so that a binding reading the name
        is refused before the run. An outcome that the condition's own `?` inputs may lift (`analyze_outcome_taint`) may leave
        an absence under every single name it always stores, since its lift resolves them so (`write_after_lift`), and so may
        an outcome declared `??`, whose failure it tolerates resolves them the same way. A `continue` outcome stores nothing, a
        `fail` outcome stops the run, and an outcome pipe that does not resolve is left out, as a sequence assumes an unresolved
        pipe delivers. The alias the condition may add is left out too: the working memory
        refuses an alias over a name it already holds, so it never replaces a value the flow types.
        """
        if visited_pipes is None:
            visited_pipes = set()
        if self.visit_key in visited_pipes:
            return {}
        memo = memo_for_walk(pipe=self, memo=self._current_walk_memo(), visited_pipes=visited_pipes)
        if memo.memory_writes is not None:
            return dict(memo.memory_writes)
        visited_pipes_with_current = {*memo.stopping_keys, self.visit_key}
        input_taints = optional_input_taints(pipe=self)
        outcome_writes: list[AlternativeWrites] = []
        for outcome_pipe_code in sorted(self.pipe_dependencies()):
            outcome_pipe = get_optional_pipe(pipe_code=outcome_pipe_code)
            if outcome_pipe is None:
                continue
            writes = outcome_pipe.memory_writes(visited_pipes=visited_pipes_with_current)
            memo.count_steps(nb_steps=1 + size_of_writes(writes=writes))
            if outcome_pipe.output.presence.is_tolerant:
                writes = writes_after_tolerated_failure(pipe_code=outcome_pipe.code, writes=writes)
            if writes and input_taints:
                trigger_scan = scan_taint_triggers(outcome_pipe, slot_taints=input_taints, visited_pipes=visited_pipes_with_current, memo=memo)
                writes = self._writes_after_outcome_lift(outcome_pipe=outcome_pipe, writes=writes, trigger_scan=trigger_scan)
            outcome_writes.append(AlternativeWrites(label=f"outcome '{outcome_pipe.code}' of pipe '{self.code}'", writes=writes))
        if self._continue_reachable:
            outcome_writes.append(AlternativeWrites(label=f"the `continue` outcome of pipe '{self.code}'", writes={}))
        written = merge_alternative_writes(alternatives=outcome_writes)
        memo.memory_writes = written
        return dict(written)

    @override
    def single_output_absence(self, *, absent_input_name: str | None, visited_pipes: set[str]) -> SlotTaint | None:
        """Why an outcome, which the request for one value is passed on to, may give nothing: it is skipped, or it is itself a
        controller declaring a list that may give none. The expression is not read, so any outcome counts.
        """
        if self.visit_key in visited_pipes:
            return None
        memo = memo_for_walk(pipe=self, memo=self._current_walk_memo(), visited_pipes=visited_pipes)
        if absent_input_name in memo.single_output_absences:
            return memo.single_output_absences[absent_input_name]
        memo.count_steps(nb_steps=len(self.pipe_dependencies()))
        absence = self._first_outcome_absence(
            input_taints=absent_input_taints(pipe=self, absent_input_name=absent_input_name),
            visited_pipes={*memo.stopping_keys, self.visit_key},
            memo=memo,
        )
        memo.single_output_absences[absent_input_name] = absence
        return absence

    def _first_outcome_absence(self, *, input_taints: dict[str, SlotTaint], visited_pipes: set[str], memo: ControllerWalkMemo) -> SlotTaint | None:
        """The absence of the first outcome, in the order of the outcome pipe codes, that may give nothing when asked for one value."""
        for outcome_pipe, trigger_scan in self._outcome_trigger_scans(input_taints=input_taints, visited_pipes=visited_pipes, memo=memo):
            trigger_taint = trigger_scan.trigger_taint
            if trigger_taint is not None:
                return trigger_taint.carried_on(step=f"pipe '{outcome_pipe.code}' may be skipped when '{trigger_scan.trigger_names[0]}' is absent")
            absence = asked_single_output_taint(
                called_pipe=outcome_pipe,
                is_one_value_asked=True,
                slot_taints=input_taints,
                output_slot_name=None,
                visited_pipes=visited_pipes,
                memo=memo,
            )
            if absence is not None:
                return absence
        return None

    @classmethod
    def _writes_after_outcome_lift(
        cls, *, outcome_pipe: PipeAbstract, writes: dict[str, MemoryWrite], trigger_scan: TaintTriggerScan
    ) -> dict[str, MemoryWrite]:
        """What an outcome stores, joined with its lift when it consumes plain one of the condition's `?` inputs."""
        trigger_taint = trigger_scan.trigger_taint
        if trigger_taint is None:
            return writes
        return {
            written_name: write_after_lift(
                memory_write=memory_write,
                lift_taint=trigger_taint.carried_on(
                    step=f"pipe '{outcome_pipe.code}' may be skipped when '{trigger_scan.trigger_names[0]}' is absent → slot '{written_name}'"
                ),
            )
            for written_name, memory_write in writes.items()
        }

    def analyze_outcome_taint(self, *, visited_pipes: set[str] | None = None) -> ConditionTaintAnalysis:
        """Static taint over the outcomes (D6): which outcome the condition's own `?` inputs may lift.

        Within the condition's frame the maybe-absent slots are exactly its own `?`-declared inputs, as in a parallel's: a
        maybe-absent slot it declares plain lifts the whole condition, which is its caller's concern. An outcome consuming one
        of them plain is lifted when it is chosen with that input absent, which resolves the condition's result, and every
        name the outcome always stores, to an absence, or to an empty list for a list (D4).

        Args:
            visited_pipes: The recursion guard of the walk this one runs inside, handed to each outcome's needed inputs;
                `None` for a walk of its own.
        """
        liftable_steps: list[LiftableStepInfo] = []
        force_consumptions: list[ForceConsumptionInfo] = []
        for outcome_pipe, trigger_scan in self._outcome_trigger_scans(input_taints=optional_input_taints(pipe=self), visited_pipes=visited_pipes):
            for asserting_name in trigger_scan.asserting_force_names:
                force_consumptions.append(
                    ForceConsumptionInfo(
                        within_pipe_ref=self.pipe_ref, pipe_ref=outcome_pipe.pipe_ref, variable_name=asserting_name, is_asserting=True
                    )
                )
            for redundant_name in trigger_scan.redundant_force_names:
                force_consumptions.append(
                    ForceConsumptionInfo(
                        within_pipe_ref=self.pipe_ref, pipe_ref=outcome_pipe.pipe_ref, variable_name=redundant_name, is_asserting=False
                    )
                )
            if trigger_scan.trigger_taint is not None:
                liftable_steps.append(
                    LiftableStepInfo(
                        within_pipe_ref=self.pipe_ref,
                        pipe_ref=outcome_pipe.pipe_ref,
                        trigger_variable_names=trigger_scan.trigger_names,
                        absence_source=trigger_scan.trigger_taint.source,
                    )
                )
        return ConditionTaintAnalysis(liftable_steps=tuple(liftable_steps), force_consumptions=tuple(force_consumptions))

    def _outcome_trigger_scans(
        self, *, input_taints: dict[str, SlotTaint], visited_pipes: set[str] | None, memo: ControllerWalkMemo | None = None
    ) -> list[tuple[PipeAbstract, TaintTriggerScan]]:
        """How each outcome pipe that resolves consumes the inputs that may be absent, in the order of the outcome pipe codes."""
        trigger_scans: list[tuple[PipeAbstract, TaintTriggerScan]] = []
        for outcome_pipe_code in sorted(self.pipe_dependencies()):
            outcome_pipe = get_optional_pipe(pipe_code=outcome_pipe_code)
            if outcome_pipe is not None:
                trigger_scan = scan_taint_triggers(outcome_pipe, slot_taints=input_taints, visited_pipes=visited_pipes, memo=memo)
                trigger_scans.append((outcome_pipe, trigger_scan))
        return trigger_scans

    @override
    def needed_inputs(self, *, visited_pipes: set[str] | None = None) -> InputStuffSpecs:
        if visited_pipes is None:
            visited_pipes = set()

        # If we've already visited this pipe, stop recursion
        if self.visit_key in visited_pipes:
            return InputStuffSpecsFactory.make_empty()

        # Built once per state of the current libraries, so an outcome pipe that several controllers reach is walked once
        # rather than once per path leading to it.
        memo = memo_for_walk(pipe=self, memo=self._current_walk_memo(), visited_pipes=visited_pipes)
        if memo.needed_inputs is not None:
            return copy_of_needed_inputs(needed_inputs=memo.needed_inputs)

        # Add this pipe to visited set for recursive calls
        visited_pipes_with_current = {*memo.stopping_keys, self.visit_key}

        needed_inputs = InputStuffSpecsFactory.make_empty()

        # Add the expression variables from self.inputs (with their declared concepts)
        # A set's order changes with the process, so the variables are walked as the inputs declare them and the outcomes by
        # name: the needs always come out in one order, and a dry run makes the same mocks of them.
        expression_variables = {get_root_from_dotted_path(path) for path in self.expression_read_paths}
        declared_variables = [input_name for input_name in self.inputs.declared_names if input_name in expression_variables]
        for var_name in [*declared_variables, *sorted(expression_variables.difference(declared_variables))]:
            if not var_name.startswith("_"):
                # Get the concept from declared inputs
                stuff_spec = self.inputs.get_required_stuff_spec(variable_name=var_name)
                needed_inputs.add_stuff_spec(
                    variable_name=var_name,
                    concept=stuff_spec.concept,
                    multiplicity=stuff_spec.multiplicity,
                    presence=stuff_spec.presence,
                    optional_items=stuff_spec.optional_items,
                )

        # Add the inputs needed by all possible target pipes
        for pipe_code in sorted(self.pipe_dependencies()):
            pipe = get_required_pipe(pipe_code=pipe_code, referring_pipe_code=self.code)
            # Use the centralized recursion detection
            pipe_needed_inputs = pipe.needed_inputs(visited_pipes=visited_pipes_with_current)
            memo.count_steps(nb_steps=1 + len(pipe_needed_inputs.root))

            for input_name, stuff_spec in pipe_needed_inputs.items:
                needed_inputs.add_stuff_spec(
                    variable_name=input_name,
                    concept=stuff_spec.concept,
                    multiplicity=stuff_spec.multiplicity,
                    presence=stuff_spec.presence,
                    optional_items=stuff_spec.optional_items,
                )

        memo.needed_inputs = copy_of_needed_inputs(needed_inputs=needed_inputs)
        return needed_inputs

    @override
    def validate_inputs_static(self):
        # Template lints: no private names, and no declared-optional input referenced unguarded in
        # the expression, which would evaluate over an undefined variable when the value is absent (D7).
        lint_authored_template(
            pipe_code=self.code,
            domain_code=self.domain_code,
            inputs=self.inputs,
            template_source=self.expression,
            template_category=TemplateCategory.EXPRESSION,
            template_label=self.expression_field,
        )
        self._refuse_expression_over_missing_items()

    def _refuse_expression_over_missing_items(self) -> None:
        """Refuse an expression that reads an input declared `X?[]`: no check says yet whether it reads a field of a missing item.

        Raises:
            PipeValidationError: ``OPTIONAL_MARKER_INVALID`` naming the input.
        """
        read_names = {get_root_from_dotted_path(path) for path in self.expression_read_paths}
        for input_name, stuff_spec in self.inputs.items:
            if not stuff_spec.optional_items or input_name not in read_names:
                continue
            concept_ref = stuff_spec.concept.concept_ref
            msg = (
                f"The {self.expression_field} of PipeCondition '{self.code}' reads '{input_name}', declared '{concept_ref}?[]', and an expression "
                f"cannot read a list whose items may be missing yet. Declare the input '{concept_ref}[]' to read the items that exist."
            )
            raise PipeValidationError(
                message=msg,
                error_type=PipeValidationErrorType.OPTIONAL_MARKER_INVALID,
                domain_code=self.domain_code,
                pipe_code=self.code,
                variable_names=[input_name],
            )

    @override
    def validate_inputs_with_library(self):
        pass

    @property
    def _continue_reachable(self) -> bool:
        return SpecialOutcome.is_continue(self.default_outcome) or any(SpecialOutcome.is_continue(outcome) for outcome in self.outcome_map.values())

    @override
    def validate_output_static(self):
        # OPTIONAL_OUTPUT_REQUIRED (D5/D6 of the Optionals design, L-260930-241424): `continue` resolves the declared output as ABSENT,
        # so a `continue`-reachable condition must declare its output optional —
        # otherwise the no-output path would be invisible to the type system, which is exactly
        # the invisible-optional wart this feature removes.
        if self._continue_reachable and not self.output.presence.is_optional:
            # Nothing here knows what the outcome pipes give, the library not being complete yet, so the advice says what loads for
            # each case: `?` over an outcome giving a list is refused in its turn (`_refuse_unfitting_outcome_multiplicity`).
            anything_ref = f"{NativeConceptCode.ANYTHING}?"
            remedy: str
            if self.output.concept.code in {NativeConceptCode.DYNAMIC, NativeConceptCode.ANYTHING}:
                remedy = f"Declare it as '{anything_ref}'."
            else:
                remedy = (
                    f"Declare it as '{self._render_output_ref(presence=AuthoredPresence.OPTIONAL)}' when every outcome pipe gives one value. A list "
                    "cannot be marked optional, so when they give lists, map that case to a pipe giving an empty list and declare "
                    f"'{self._render_output_ref(multiplicity=True)}'. '{anything_ref}' takes any outcome."
                )
            msg = (
                f"PipeCondition '{self.code}' can resolve to 'continue', which resolves the declared output as absent, "
                f"but its output '{self.output.concept.concept_ref}' is not declared optional. {remedy} "
                "A '??' in place of the '?' also leaves the output absent when the condition fails."
            )
            raise PipeValidationError(
                message=msg,
                error_type=PipeValidationErrorType.OPTIONAL_OUTPUT_REQUIRED,
                domain_code=self.domain_code,
                pipe_code=self.code,
                provided_concept_code=self.output.concept.concept_ref,
            ).with_params(input=PIPE_OUTPUT_NAME, site=MethodOptionalUnhandledSite.CONDITION_OUTPUT)

    def _render_output_ref(
        self, *, concept: Concept | None = None, multiplicity: VariableMultiplicity | None = None, presence: AuthoredPresence = AuthoredPresence.PLAIN
    ) -> str:
        """An output as this condition's bundle would declare it, of the declared output's own concept unless another is given."""
        return StuffSpec(concept=concept or self.output.concept, multiplicity=multiplicity, presence=presence).to_bundle_representation(
            relative_to_domain=self.domain_code
        )

    @property
    def _is_output_open_to_any_outcome(self) -> bool:
        """Whether the declared output is one `Anything` or `Dynamic`, which takes one value or a list of any concept."""
        return not self.output.is_multiple() and self.output.concept.code in {NativeConceptCode.DYNAMIC, NativeConceptCode.ANYTHING}

    def _refuse_unfitting_outcome_multiplicity(self, *, outcome_pipes: list[PipeAbstract]) -> None:
        """Refuse an outcome pipe whose output multiplicity the declared output does not fit, the default outcome's included.

        What reads the condition's result is checked against the declaration, so an outcome giving a list under a declared single
        value, or the reverse, would reach it unchecked. An open list takes a fixed count, and an outcome always giving one value,
        which the run makes a list of one item (`OneItemListWrap`); a fixed count takes only itself. One `Anything` or `Dynamic`
        takes any outcome. The presence markers are otherwise compared apart from this.

        Raises:
            PipeValidationError: ``INADEQUATE_OUTPUT_MULTIPLICITY`` naming the outcome pipe, and what to declare instead.
        """
        if self._is_output_open_to_any_outcome:
            return
        unfitting_pipes = [
            outcome_pipe
            for outcome_pipe in outcome_pipes
            if not is_multiplicity_compatible(source_multiplicity=outcome_pipe.output.multiplicity, target_multiplicity=self.output.multiplicity)
        ]
        if not unfitting_pipes:
            return
        skippable_pipe_refs = self._skippable_outcome_refs()
        unfitting_pipe = next(
            (
                outcome_pipe
                for outcome_pipe in unfitting_pipes
                if not self._is_wrapped_as_one_item(outcome_pipe=outcome_pipe, list_spec=self.output, skippable_pipe_refs=skippable_pipe_refs)
            ),
            None,
        )
        if unfitting_pipe is None:
            return
        declared_ref = self.output.to_bundle_representation(relative_to_domain=self.domain_code)
        outcome_ref = unfitting_pipe.output.to_bundle_representation(relative_to_domain=self.domain_code)
        msg = (
            f"PipeCondition '{self.code}' declares its output as '{declared_ref}', but its outcome pipe '{unfitting_pipe.code}' gives "
            f"'{outcome_ref}'{self._unwrapped_note(outcome_pipe=unfitting_pipe, skippable_pipe_refs=skippable_pipe_refs)}. "
            f"{self._multiplicity_remedy(outcome_pipes=outcome_pipes, skippable_pipe_refs=skippable_pipe_refs)}"
        )
        raise PipeValidationError(
            message=msg,
            error_type=PipeValidationErrorType.INADEQUATE_OUTPUT_MULTIPLICITY,
            domain_code=self.domain_code,
            pipe_code=self.code,
            provided_concept_code=unfitting_pipe.output.concept.concept_ref,
            required_concept_codes=[self.output.concept.concept_ref],
        ).with_params(
            declared=multiplicity_kind(multiplicity=self.output.multiplicity),
            # Never a fixed count, as the advice never recommends one: an open list takes any.
            expected=MethodOutputMultiplicityMismatchExpected.LIST
            if unfitting_pipe.output.is_multiple()
            else MethodOutputMultiplicityMismatchExpected.SINGLE,
        )

    def _skippable_outcome_refs(self) -> set[str]:
        """The outcome pipes giving one value that a run skips when one of the condition's optional inputs is absent."""
        return {
            outcome_pipe.pipe_ref
            for outcome_pipe, trigger_scan in self._outcome_trigger_scans(input_taints=optional_input_taints(pipe=self), visited_pipes=None)
            if not outcome_pipe.output.is_multiple() and trigger_scan.trigger_taint is not None
        }

    @staticmethod
    def _is_wrapped_as_one_item(*, outcome_pipe: PipeAbstract, list_spec: StuffSpec, skippable_pipe_refs: set[str]) -> bool:
        """Whether an outcome pipe always gives one value, which the run makes the one item of the list `list_spec` declares."""
        return outcome_pipe.output.fulfils_as_one_item(list_spec=list_spec) and outcome_pipe.pipe_ref not in skippable_pipe_refs

    def _unwrapped_note(self, *, outcome_pipe: PipeAbstract, skippable_pipe_refs: set[str]) -> str:
        """Why an open list does not take the one value an outcome pipe gives, as it takes others, empty when it is no such case."""
        if normalize_variable_multiplicity(multiplicity=self.output.multiplicity) is not True:
            return ""
        if outcome_pipe.output.presence.is_optional:
            return ", which may be absent, and an absent value is not an empty list"
        if outcome_pipe.pipe_ref in skippable_pipe_refs:
            return " and may be skipped, its result then absent, and an absent value is not an empty list"
        return ", which may itself be a list"

    def _multiplicity_remedy(self, *, outcome_pipes: list[PipeAbstract], skippable_pipe_refs: set[str]) -> str:
        """What to change when an outcome's multiplicity does not fit: an output this check and those after it accept, so its
        concept and its `?` are advised with its multiplicity. A list is advised open, which takes any count and one value.
        """
        outcome_concepts = {outcome_pipe.output.concept.concept_ref: outcome_pipe.output.concept for outcome_pipe in outcome_pipes}
        anything_concept = get_native_concept(native_concept=NativeConceptCode.ANYTHING)
        common_concept = next(iter(outcome_concepts.values())) if len(outcome_concepts) == 1 else anything_concept
        presence = AuthoredPresence.PLAIN
        if self._may_output_be_absent():
            # A declared `??` is kept: it says the same of the value, and more of the condition's failures.
            presence = self.output.presence if self.output.presence.is_optional else AuthoredPresence.OPTIONAL
        # An outcome declared `X?[]` is only taken by an output declared so.
        has_optional_items = self.output.optional_items or any(outcome_pipe.output.optional_items for outcome_pipe in outcome_pipes)
        open_list_spec = StuffSpec(concept=common_concept, multiplicity=True, optional_items=has_optional_items)
        list_ref = open_list_spec.to_bundle_representation(relative_to_domain=self.domain_code)
        if not any(outcome_pipe.output.is_multiple() for outcome_pipe in outcome_pipes):
            return f"Declare the condition's output as '{self._render_output_ref(concept=common_concept, presence=presence)}'."
        is_list_taking_all = all(
            outcome_pipe.output.is_multiple()
            or self._is_wrapped_as_one_item(outcome_pipe=outcome_pipe, list_spec=open_list_spec, skippable_pipe_refs=skippable_pipe_refs)
            for outcome_pipe in outcome_pipes
        )
        if is_list_taking_all and not self._continue_reachable:
            return f"Declare the condition's output as '{list_ref}'."
        any_outcome_ref = self._render_output_ref(concept=anything_concept, presence=presence)
        list_advice: str
        if is_list_taking_all:
            list_advice = "replace 'continue' with a pipe giving an empty list"
        else:
            continue_advice = ", with a pipe giving an empty one in place of 'continue'" if self._continue_reachable else ""
            list_advice = f"make every outcome give a list{continue_advice}"
        return f"Declare the condition's output as '{any_outcome_ref}', which takes any outcome, or {list_advice}, and declare it as '{list_ref}'."

    def _may_output_be_absent(self) -> bool:
        """Whether a single declared output has to carry `?` or `??`, or carries one already: a list is never absent, only empty."""
        if self._continue_reachable or self.output.presence.is_optional:
            return True
        return any(
            not outcome_pipe.output.is_multiple() and (outcome_pipe.output.presence.is_optional or trigger_scan.trigger_taint is not None)
            for outcome_pipe, trigger_scan in self._outcome_trigger_scans(input_taints=optional_input_taints(pipe=self), visited_pipes=None)
        )

    @override
    def validate_output_with_library(self):
        """Validate the output for the pipe condition.

        Rules:
        1. The output's multiplicity MUST fit every mapped pipe's, unless the output is one Anything or Dynamic. An open list also
           fits a mapped pipe that always gives one value.
        2. If all mapped pipes have the same output concept, PipeCondition's output MUST be that same concept.
        3. If mapped pipes have different output concepts, PipeCondition's output MUST be Anything.

        Special outcomes (CONTINUE/FAIL) do not influence the output validation - only actual pipes matter.
        When there are no mapped pipes (all special outcomes), any output is allowed.
        """
        mapped_pipe_codes = self.pipe_dependencies()
        if not mapped_pipe_codes:
            # No actual pipes to validate against (all special outcomes)
            return

        # Checked before the presence markers and the concepts, whose advice then holds for a multiplicity that fits: a `?`, which no
        # list can carry, is only ever asked of a condition whose outcomes give one value.
        self._refuse_unfitting_outcome_multiplicity(
            outcome_pipes=[get_required_pipe(pipe_code=pipe_code, referring_pipe_code=self.code) for pipe_code in sorted(mapped_pipe_codes)]
        )

        # An outcome's list that may hold failed items has to be seen as one: `X?[]` says so, and one `Anything` or `Dynamic` takes
        # the list as it is.
        if self.output.is_multiple() and not self.output.optional_items:
            for pipe_code in sorted(mapped_pipe_codes):
                mapped_pipe = get_required_pipe(pipe_code=pipe_code, referring_pipe_code=self.code)
                if mapped_pipe.output.optional_items:
                    given_ref = mapped_pipe.output.to_bundle_representation(relative_to_domain=mapped_pipe.domain_code)
                    raise make_failed_items_refusal(
                        controller=self,
                        source=f"its outcome pipe '{mapped_pipe.code}' declares its output '{given_ref}'",
                        input_name=pipe_code,
                        site=MethodOptionalUnhandledSite.CONDITION,
                    )

        # Boundary taint (D6): a mapped pipe with an optional output makes this condition's own
        # output maybe-absent, so the condition must declare `?` too — otherwise the taint would
        # silently escape through the condition boundary.
        if not self.output.presence.is_optional:
            for pipe_code in sorted(mapped_pipe_codes):
                mapped_pipe = get_required_pipe(pipe_code=pipe_code, referring_pipe_code=self.code)
                if mapped_pipe.output.presence.is_optional:
                    msg = (
                        f"PipeCondition '{self.code}' maps outcome pipe '{pipe_code}' whose output "
                        f"'{mapped_pipe.output.concept.concept_ref}' is declared optional, but the condition's own output "
                        f"'{self.output.concept.concept_ref}' is not. Declare the condition's output optional "
                        f"('{self.output.concept.concept_ref}?', or '{self.output.concept.concept_ref}??' for its failures to leave it "
                        "absent too) so the maybe-absent result stays visible downstream."
                    )
                    raise PipeValidationError(
                        message=msg,
                        error_type=PipeValidationErrorType.OPTIONAL_NOT_HANDLED,
                        domain_code=self.domain_code,
                        pipe_code=self.code,
                        provided_concept_code=self.output.concept.concept_ref,
                    ).with_params(input=pipe_code, site=MethodOptionalUnhandledSite.CONDITION)
            # An outcome that the condition's own `?` inputs may lift resolves the condition's result absent, unless the
            # result is a list, which the lift leaves empty (D4). The expression is not read, so an outcome it chooses only
            # when the input is present is refused too, and forcing the input on that outcome (`!`) is the guarded remedy.
            for outcome_pipe, trigger_scan in self._outcome_trigger_scans(input_taints=optional_input_taints(pipe=self), visited_pipes=None):
                if trigger_scan.trigger_taint is None:
                    continue
                if is_plural_step_result(outcome_pipe, step_output_multiplicity=None, has_batch_params=False):
                    continue
                trigger_name = trigger_scan.trigger_names[0]
                msg = (
                    f"PipeCondition '{self.code}' maps outcome pipe '{outcome_pipe.code}', which is skipped when its input "
                    f"'{trigger_name}' is absent, and the condition declares '{trigger_name}' optional, so a run without it "
                    f"resolves the condition's output absent, but that output '{self.output.concept.concept_ref}' is not declared "
                    f"optional. Declare the condition's output optional ('{self.output.concept.concept_ref}?', or "
                    f"'{self.output.concept.concept_ref}??' for its failures to leave it absent too) so the maybe-absent "
                    f"result stays visible downstream, or declare '{trigger_name}' optional on '{outcome_pipe.code}' and handle "
                    f"its absence there. When the condition's expression chooses '{outcome_pipe.code}' only with '{trigger_name}' "
                    f"present, which validation does not read, declare '{trigger_name}' forced on '{outcome_pipe.code}' with '!', "
                    "so that a run reaching it without the input fails instead of resolving the output absent."
                )
                raise PipeValidationError(
                    message=msg,
                    error_type=PipeValidationErrorType.OPTIONAL_NOT_HANDLED,
                    domain_code=self.domain_code,
                    pipe_code=self.code,
                    provided_concept_code=self.output.concept.concept_ref,
                    variable_names=[trigger_name],
                ).with_params(input=trigger_name, site=MethodOptionalUnhandledSite.CONDITION)

        # Collect all unique output concept refs from mapped pipes
        mapped_output_refs: set[str] = set()
        for pipe_code in mapped_pipe_codes:
            pipe = get_required_pipe(pipe_code=pipe_code, referring_pipe_code=self.code)
            mapped_output_refs.add(pipe.output.concept.concept_ref)

        all_outputs_same = len(mapped_output_refs) == 1

        if all_outputs_same:
            # All mapped pipes have the same output - PipeCondition MUST use that same output
            expected_output_ref = next(iter(mapped_output_refs))
            if self.output.concept.concept_ref not in {expected_output_ref, NativeConceptCode.ANYTHING.concept_ref}:
                msg = (
                    f"All mapped pipes of PipeCondition '{self.code}' have the same output concept "
                    f"'{expected_output_ref}', but PipeCondition declares output '{self.output.concept.concept_ref}'. "
                    f"When all mapped pipes share the same output, the PipeCondition must use that exact output."
                )
                raise PipeValidationError(
                    message=msg,
                    error_type=PipeValidationErrorType.INADEQUATE_OUTPUT_CONCEPT,
                    domain_code=self.domain_code,
                    pipe_code=self.code,
                    provided_concept_code=self.output.concept.concept_ref,
                    required_concept_codes=[expected_output_ref],
                ).with_params(
                    declared=self.output.concept.concept_ref,
                    expected=[expected_output_ref, NativeConceptCode.ANYTHING.concept_ref],
                    pipe_type=self.type,
                )
        # Mapped pipes have different outputs - PipeCondition MUST use Dynamic
        elif self.output.concept.concept_ref != NativeConceptCode.ANYTHING.concept_ref:
            msg = (
                f"Mapped pipes of PipeCondition '{self.code}' have different output concepts: "
                f"{sorted(mapped_output_refs)}. When mapped pipes have different outputs, "
                f"the PipeCondition must declare its output as '{NativeConceptCode.ANYTHING.concept_ref}', "
                f"but it declares '{self.output.concept.concept_ref}'."
            )
            raise PipeValidationError(
                message=msg,
                error_type=PipeValidationErrorType.INADEQUATE_OUTPUT_CONCEPT,
                domain_code=self.domain_code,
                pipe_code=self.code,
                provided_concept_code=self.output.concept.concept_ref,
                required_concept_codes=[NativeConceptCode.ANYTHING.concept_ref],
            ).with_params(declared=self.output.concept.concept_ref, expected=[NativeConceptCode.ANYTHING.concept_ref], pipe_type=self.type)

    @override
    async def _validate_before_run(
        self, *, job_metadata: JobMetadata, working_memory: WorkingMemory, pipe_run_params: PipeRunParams, output_name: str | None = None
    ):
        evaluated_expression = await self._render_expression(
            job_metadata=job_metadata, working_memory=working_memory, pipe_run_params=pipe_run_params
        )
        if not evaluated_expression or evaluated_expression == "None":
            # The expression is the caller's own method, rendered over their run's data: when it renders
            # nothing, no outcome can be chosen, and the method is theirs to fix. The message names only the pipe.
            error_msg = f"PipeCondition '{self.code}': Conditional expression returned no result"
            raise (
                PipeRunError(
                    pipe_code=self.code,
                    message=error_msg,
                    run_mode=pipe_run_params.run_mode,
                ).with_error_code(CoreCode.PIPE_CONDITION_UNMATCHED)
            )

    @override
    async def _validate_after_run(
        self, *, job_metadata: JobMetadata, working_memory: WorkingMemory, pipe_run_params: PipeRunParams, output_name: str | None = None
    ):
        pass

    async def _load_stored_values_read_by_expression(
        self, *, job_metadata: JobMetadata, working_memory: WorkingMemory, pipe_run_params: PipeRunParams
    ) -> None:
        """Load, through a leaf, the stored values the expression reads, so it renders over their text.

        The expression renders here, in the controller, which on a host runtime is workflow code that reads no storage.
        A stored text never loaded that the expression reads, by its path or by a path above or below it, is loaded
        through the content generator's `load_stored_texts` leaf; one beside what it reads, such as a sibling field, is
        not. An expression reading only inline values dispatches nothing.
        """
        try:
            read_paths = self.expression_read_paths
        except Jinja2DetectVariablesError:
            # The render that follows refuses the expression with the method's own error, which names the field.
            return
        await load_stored_values_read_from_memory(
            memory=working_memory, read_paths=read_paths, job_metadata=job_metadata, cogt_run_params=pipe_run_params.cogt_run_params
        )

    async def _render_expression(self, *, job_metadata: JobMetadata, working_memory: WorkingMemory, pipe_run_params: PipeRunParams) -> str:
        """Render the conditional expression over the run's data, the stored values it reads loaded first.

        Raises:
            PipeRunError: `method.template_invalid` when the expression cannot render as written, such as a filter or
                a test inside a branch that the expression environment does not define, which only rendering that
                branch finds. The message names the pipe, the field the bundle wrote the expression in and what Jinja2
                refused, never the expression's text, and the refusal is located on that field, as a refusal of the
                template sandbox is.
        """
        await self._load_stored_values_read_by_expression(job_metadata=job_metadata, working_memory=working_memory, pipe_run_params=pipe_run_params)
        try:
            with locating_template_refusal(template_field=self.expression_field):
                return await render_template(
                    template=self.expression,
                    category=TemplateCategory.EXPRESSION,
                    context=working_memory.generate_context(),
                )
        except Jinja2TemplateInvalidError as exc:
            if not exc.template_owner.is_method:
                # One of Pipelex's own templates, reached from the expression's render: ours, kept as it is.
                raise
            msg = f"PipeCondition '{self.code}': its {self.expression_field} cannot render: {exc.fault}"
            raise (
                PipeRunError(message=msg, run_mode=pipe_run_params.run_mode, pipe_code=self.code, field=self.expression_field)
                .with_error_code(CoreCode.METHOD_TEMPLATE_INVALID)
                .with_params(template=self.expression_field, finding=exc.fault)
            ) from exc

    async def _evaluate_expression(
        self,
        *,
        job_metadata: JobMetadata,
        working_memory: WorkingMemory,
        pipe_run_params: PipeRunParams,
    ) -> str:
        """Evaluate the conditional expression and select the appropriate pipe.

        Args:
            job_metadata: The step's metadata, under which a stored value the expression reads is loaded
            working_memory: The working memory context for evaluation
            pipe_run_params: The run's parameters, whose mode a refusal of the expression reports

        Returns:
            The evaluated expression
        """
        evaluated_expression = await self._render_expression(
            job_metadata=job_metadata, working_memory=working_memory, pipe_run_params=pipe_run_params
        )

        if self.add_alias_from_expression_to:
            working_memory.add_alias(
                alias=evaluated_expression,
                target=self.add_alias_from_expression_to,
            )

        return evaluated_expression

    @override
    async def _live_run_controller_pipe(
        self,
        *,
        job_metadata: JobMetadata,
        working_memory: WorkingMemory,
        pipe_run_params: PipeRunParams,
        output_name: str | None = None,
        library_crate: "LibraryCrate | None" = None,
    ) -> PipeOutput:
        # Read before a request the declared list already meets is dropped: the result is still compared with it.
        asked_multiplicity = pipe_run_params.compared_output_multiplicity
        pipe_run_params = self._outcome_run_params(pipe_run_params=pipe_run_params)
        evaluated_expression = await self._evaluate_expression(
            job_metadata=job_metadata, working_memory=working_memory, pipe_run_params=pipe_run_params
        )
        # Select the outcome based on the evaluated expression
        outcome = self.outcome_map.get(evaluated_expression, self.default_outcome)

        # The condition records its choice the moment the choice is final, before anything runs under it: at once for
        # `continue` and `fail`, which run nothing, and for a pipe once its inputs are known to be there to run it.

        # Handle continue case (phase 1): `continue` resolves the declared output as
        # ABSENT — a declared-absent record with provenance, memory otherwise unchanged. A previous
        # main stuff stays under its own name (the migration idiom: consume it explicitly
        # downstream); it no longer passes through as this pipe's output.
        if SpecialOutcome.is_continue(outcome):
            self._record_resolution(job_metadata=job_metadata, evaluated_expression=evaluated_expression, outcome=outcome)
            # The reason names only the pipe and the outcome: a pipe that force-unwraps this output quotes it in its
            # failure, and the value the expression rendered can be literal text of a condition a host library
            # declared. The execution data above keeps that value.
            self._record_declared_absent_output(
                working_memory=working_memory,
                output_name=output_name,
                reason=f"PipeCondition '{self.code}' resolved to its 'continue' outcome",
            )
            return PipeOutput(working_memory=working_memory, pipeline_run_id=job_metadata.run_metadata.pipeline_run_id)

        if SpecialOutcome.is_fail(outcome):
            self._record_resolution(job_metadata=job_metadata, evaluated_expression=evaluated_expression, outcome=outcome)
            # The caller's method maps this outcome to 'fail' on purpose, a refusal of the run it was given. The
            # message names only the pipe: the value the expression rendered can be literal text of the expression,
            # or an outcome key, of a condition a host library declared. The execution data above keeps that value.
            msg = f"PipeCondition '{self.code}' failed with outcome: {outcome}."
            raise (
                PipeRunError(message=msg, run_mode=pipe_run_params.run_mode, pipe_code=self.code)
                .with_error_code(CoreCode.PIPE_CONDITION_REFUSED)
                .with_params(outcome=outcome)
            )

        chosen_pipe = get_required_pipe(pipe_code=outcome, referring_pipe_code=self.code)

        # Get required variables and validate they exist in working memory
        # Extract root names from full paths for looking up stuffs in working memory
        required_variables = chosen_pipe.required_variables()
        # TODO: Merge `needed_inputs` and `required_variables` methods for cleaner code.
        required_stuff_names = {get_root_from_dotted_path(req_var) for req_var in required_variables if not req_var.startswith("_")}
        # A variable declared optional (`?`) on the chosen pipe is never presence-required (the
        # `@?` fix, D7): the pipe runs with the slot absent and its guarded templates handle it.
        required_stuff_names = {
            name
            for name in required_stuff_names
            if not ((declared_spec := chosen_pipe.inputs.root.get(name)) is not None and declared_spec.presence.is_optional)
        }
        # A recorded absence is not a miss: the chosen pipe's own gate applies the trichotomy
        # (skip / run / force). Only a name with neither a value nor a record is a hard miss.
        missing_names = working_memory.list_missing_names(names=required_stuff_names)
        if missing_names:
            # The caller's request or an earlier step of their method left out what the chosen pipe needs. The
            # message names only the pipes and the input names.
            missing_names_str = ", ".join(missing_names)
            msg = f"PipeCondition '{self.code}' chose pipe '{outcome}', whose required inputs are missing: {missing_names_str}."
            raise (
                PipeRunError(message=msg, run_mode=pipe_run_params.run_mode, pipe_code=self.code)
                .with_error_code(CoreCode.PIPE_INPUT_UNRESOLVED)
                .with_params(variable=missing_names_str)
            )

        # Recorded only now: a choice whose pipe cannot run is a failure of the condition, never an outcome it took.
        self._record_resolution(job_metadata=job_metadata, evaluated_expression=evaluated_expression, outcome=outcome)
        wrap = self._owed_wrap(outcome_pipe=chosen_pipe, pipe_run_params=pipe_run_params)
        pipe_output = await get_pipe_router().run(
            pipe_job=PipeJobFactory.make_pipe_job(
                pipe=chosen_pipe,
                job_metadata=job_metadata.for_child_at(segment=self.outcome_group_segment(pipe=chosen_pipe), run_mode=pipe_run_params.run_mode),
                working_memory=working_memory,
                pipe_run_params=wrap.giving_run_params() if wrap else pipe_run_params,
                output_name=output_name,
                library_crate=library_crate,
            ),
        )
        if wrap:
            wrap.apply(working_memory=pipe_output.working_memory, output_name=output_name, job_metadata=job_metadata)
        refuse_unhonoured_request(
            asked_multiplicity=asked_multiplicity,
            asked_pipe=self,
            giving_pipe=chosen_pipe,
            working_memory=pipe_output.working_memory,
            pipe_run_params=pipe_run_params,
        )
        return pipe_output

    def _outcome_run_params(self, *, pipe_run_params: PipeRunParams) -> PipeRunParams:
        """The run params the outcomes run with: the caller's, without a request the declared list already meets, and with no
        comparison below this condition when its own result is held to none.

        A sequence or a condition an outcome runs would otherwise refuse a list that the `Anything` declared here allows.
        """
        pipe_run_params = drop_request_already_met(controller=self, pipe_run_params=pipe_run_params)
        asked_multiplicity = pipe_run_params.compared_output_multiplicity
        if asked_multiplicity is None or is_request_comparable(asked_multiplicity=asked_multiplicity, asked_pipe=self):
            return pipe_run_params
        return pipe_run_params.model_copy(update={"is_output_multiplicity_compared": False})

    def _owed_wrap(self, *, outcome_pipe: PipeAbstract, pipe_run_params: PipeRunParams) -> OneItemListWrap | None:
        """The wrap owed when this condition declares a list over an outcome pipe giving one value, else None."""
        return OneItemListWrap.make_if_owed(
            controller=self,
            giving_pipe=outcome_pipe,
            given_spec=outcome_pipe.output,
            pipe_run_params=pipe_run_params,
        )

    def outcome_group_segment(self, *, pipe: PipeAbstract) -> str:
        """The invocation-path segment of the outcome group that runs `pipe`.

        The outcomes that run one pipe form one group, the default included: the group is named by the first key, in the
        order the outcome map declares them, that runs its pipe, and a group only the default outcome runs is `default`.
        A live run, which takes one group, and a dry run, which runs the pipe of every group, so name each pipe by the
        same path. Outcomes are told apart by the pipe the library resolves each to, never by how they spell it: a
        dependency's pipe may be written `alias->domain.code` in one outcome and `alias->code` in another, and both run
        the one pipe. An outcome naming no pipe the library holds runs nothing here, so it joins no group.

        Args:
            pipe: The pipe an outcome runs, as the library resolves it.
        """
        for outcome_key, outcome_value in self.outcome_map.items():
            if outcome_value in SpecialOutcome.value_list():
                continue
            if get_optional_pipe(pipe_code=outcome_value) is pipe:
                return outcome_segment(outcome_key=outcome_key)
        return DEFAULT_OUTCOME_SEGMENT

    def outcome_group_pipes(self) -> list[PipeAbstract]:
        """The pipe of each outcome group, once per group, in the order a dry run runs them.

        A dry run cannot know which outcome a live run takes, so it runs the pipe of every group, and runs it once
        however many outcomes run it and however they spell it: the outcomes are grouped by the pipe the library
        resolves each to, as `outcome_group_segment` groups them. The groups run in the order of the sorted spellings
        of their pipes, the default outcome's pipe last, so that the steps after the condition read the value a live
        run falls back to when nothing matches, and the order is a property of the method rather than of set iteration.

        Raises:
            PipeNotFoundError: An outcome names a pipe the library does not hold.
        """
        pipes_by_visit_key: dict[str, PipeAbstract] = {}
        for pipe_code in sorted(self.pipe_dependencies()):
            outcome_pipe = get_required_pipe(pipe_code=pipe_code, referring_pipe_code=self.code)
            pipes_by_visit_key.setdefault(outcome_pipe.visit_key, outcome_pipe)
        group_pipes = list(pipes_by_visit_key.values())
        if not self.default_outcome or self.default_outcome in SpecialOutcome.value_list():
            return group_pipes
        default_pipe = get_required_pipe(pipe_code=self.default_outcome, referring_pipe_code=self.code)
        return [outcome_pipe for outcome_pipe in group_pipes if outcome_pipe is not default_pipe] + [default_pipe]

    def _record_resolution(self, *, job_metadata: JobMetadata, evaluated_expression: str, outcome: str) -> None:
        """Record the outcome a live run chose, in the execution data and as the condition's resolution trace event.

        The execution data keeps the value the expression rendered and the outcome it selected, a pipe code or a special
        outcome. The trace event names the outcome by the key of the outcome map the value matched, or by None when it
        matched none and the default outcome was taken, since `"default"` can itself be a key.

        Args:
            job_metadata: The condition's job metadata, whose trace context names its graph node.
            evaluated_expression: The value the condition's expression rendered.
            outcome: The outcome selected: a pipe code, `continue` or `fail`.
        """
        execution_data_dict: dict[str, Any] = {
            "evaluated_expression": evaluated_expression,
            "selected_outcome": outcome,
        }
        # The words of the outcome taken, when its table gives any: a run view shows its label, and its tone.
        words = self.outcome_words.get(evaluated_expression) if evaluated_expression in self.outcome_map else self.default_outcome_words
        if words is not None:
            if words.label is not None:
                execution_data_dict["selected_outcome_label"] = words.label
            if words.description is not None:
                execution_data_dict["selected_outcome_description"] = words.description
            if words.tone is not None:
                execution_data_dict["selected_outcome_tone"] = words.tone
        self._register_execution_data(job_metadata=job_metadata, execution_data=execution_data_dict)
        trace_node = self._trace_node(job_metadata=job_metadata)
        if trace_node is None:
            return
        trace_node.tracer_manager.register_condition_resolution(
            lookup_key=trace_node.lookup_key,
            condition_node_id=trace_node.node_id,
            rendered_value=evaluated_expression,
            selected_outcome=evaluated_expression if evaluated_expression in self.outcome_map else None,
        )

    @override
    async def _dry_run_controller_pipe(
        self,
        *,
        job_metadata: JobMetadata,
        working_memory: WorkingMemory,
        pipe_run_params: PipeRunParams,
        output_name: str | None = None,
        library_crate: "LibraryCrate | None" = None,
    ) -> PipeOutput:
        # Read before a request the declared list already meets is dropped: the result is still compared with it.
        asked_multiplicity = pipe_run_params.compared_output_multiplicity
        pipe_run_params = self._outcome_run_params(pipe_run_params=pipe_run_params)
        # Validate that the expression template is valid
        try:
            _ = self.expression_read_paths
        except Jinja2DetectVariablesError as exc:
            # Nothing is logged here: the refusal raised below is the failure, and whoever handles it reports it.
            # The expression is the caller's own method. The message quotes neither the expression nor the parser's
            # diagnosis, which names the token it stopped at: the condition may be a host library's, whose text
            # must not reach the caller. The line locates the fault. It is raised from the parser's own error,
            # past the `Jinja2DetectVariablesError` that quotes the expression: a run failure reports the innermost
            # Pipelex error on its chain (`find_root_fault`), which must be this refusal.
            msg = f"Dry run failed for pipe '{self.code}' (PipeCondition): its expression {describe_expression_parse_failure(error=exc)}."
            raise (
                PipeRunError(message=msg, run_mode=pipe_run_params.run_mode, pipe_code=self.code)
                .with_error_code(CoreCode.METHOD_TEMPLATE_INVALID)
                .with_params(template="expression", finding=describe_expression_parse_failure(error=exc))
            ) from exc.__cause__

        # Validate that all values in the outcomes map (appart from special outcomes) do exist as pipe codes
        all_pipe_codes = set(self.outcome_map.values())
        if self.default_outcome:
            all_pipe_codes.add(self.default_outcome)
        all_pipe_codes -= set(SpecialOutcome.value_list())

        missing_pipes = sorted(pipe_code for pipe_code in all_pipe_codes if not get_optional_pipe(pipe_code=pipe_code))

        if missing_pipes:
            # The caller's method names these pipes in its outcomes. The message names only the pipe codes.
            missing_pipes_str = ", ".join(missing_pipes)
            msg = f"Dry run failed for PipeCondition '{self.code}': its outcomes name pipes that do not exist: {missing_pipes_str}."
            raise (
                PipeRunError(message=msg, run_mode=pipe_run_params.run_mode, pipe_code=self.code)
                .with_error_code(CoreCode.METHOD_PIPE_UNRESOLVED)
                .with_params(missing=missing_pipes_str)
            )

        # A dry run cannot know which outcome a live run takes, so the pipe of every outcome group
        # runs, once per group (`outcome_group_pipes`). Each group but the last runs on a copy of the
        # memory and run params this condition received, as PipeParallel runs its branches: no group
        # sees what a sibling wrote, and the memory this condition leaves is the one a live run
        # choosing the last group would leave. The last group is the default outcome's, so the steps
        # after the condition read the value a live run falls back to when nothing matches. The graph
        # then shows the condition's result as one stuff that every outcome produces, which the merge
        # registered below records.
        received_stuff_codes = {stuff.stuff_code for stuff in working_memory.root.values()}
        outcome_slots: list[DryRunOutcomeSlot] = []
        outcome_pipes = self.outcome_group_pipes()
        for outcome_index, outcome_pipe in enumerate(outcome_pipes):
            is_last_outcome = outcome_index == len(outcome_pipes) - 1
            outcome_run_params = pipe_run_params if is_last_outcome else pipe_run_params.make_deep_copy()
            wrap = self._owed_wrap(outcome_pipe=outcome_pipe, pipe_run_params=outcome_run_params)
            outcome_output = await outcome_pipe.run_pipe(
                job_metadata=job_metadata.for_child_at(segment=self.outcome_group_segment(pipe=outcome_pipe), run_mode=pipe_run_params.run_mode),
                working_memory=working_memory if is_last_outcome else working_memory.make_deep_copy(),
                pipe_run_params=wrap.giving_run_params() if wrap else outcome_run_params,
                output_name=output_name,
                library_crate=library_crate,
            )
            if wrap:
                wrap.apply(working_memory=outcome_output.working_memory, output_name=output_name, job_metadata=job_metadata)
            # Each outcome is compared, since the step running this condition sees the last one's result alone.
            refuse_unhonoured_request(
                asked_multiplicity=asked_multiplicity,
                asked_pipe=self,
                giving_pipe=outcome_pipe,
                working_memory=outcome_output.working_memory,
                pipe_run_params=outcome_run_params,
            )
            outcome_slots.append(
                DryRunOutcomeSlot(
                    declared_concept=outcome_pipe.output.concept.code,
                    declared_list=wrap is not None or outcome_pipe.output.is_multiple(),
                    stuff=outcome_output.working_memory.get_optional_main_stuff(),
                )
            )
        self._register_dry_run_output_merge(
            job_metadata=job_metadata,
            pipe_run_params=pipe_run_params,
            received_stuff_codes=received_stuff_codes,
            outcome_slots=outcome_slots,
        )
        execution_data_dict: dict[str, Any] = {
            "evaluated_expression": "dry_run",
            "selected_outcome": "all_outcomes",
        }
        self._register_execution_data(job_metadata=job_metadata, execution_data=execution_data_dict)
        # Dry-run parity with the live `continue` arm: with only special outcomes mapped, no pipe
        # dry-ran into this memory. When `continue` is reachable the declared output resolves
        # absent, memory otherwise unchanged (the static rule "continue-reachable ⇒ `?` output" is
        # Step D's OPTIONAL_OUTPUT_REQUIRED). A fail-only condition has no absent arm — every live
        # path raises — so fabricating an absence would let dry-run bless a method that can only
        # fail at runtime.
        if not self.pipe_dependencies():
            if not self._continue_reachable:
                # The caller's method maps every outcome to 'fail'. The message names only the pipe.
                msg = (
                    f"PipeCondition '{self.code}' maps every outcome (and the default) to 'fail': "
                    f"every live run of this pipe raises. Map at least one outcome to a pipe or to 'continue'."
                )
                raise (
                    PipeRunError(message=msg, run_mode=pipe_run_params.run_mode, pipe_code=self.code)
                    .with_error_code(CoreCode.METHOD_SCHEMA_VIOLATION)
                    .with_params(field_path=f"pipe.{self.code}.outcomes", finding="every outcome and the default map to 'fail'")
                )
            self._record_declared_absent_output(
                working_memory=working_memory,
                output_name=output_name,
                reason=f"dry run of PipeCondition '{self.code}': all outcomes are special, the declared output resolves absent",
            )
        return PipeOutput(working_memory=working_memory, pipeline_run_id=job_metadata.run_metadata.pipeline_run_id)

    def _register_dry_run_output_merge(
        self,
        *,
        job_metadata: JobMetadata,
        pipe_run_params: PipeRunParams,
        received_stuff_codes: set[str],
        outcome_slots: list[DryRunOutcomeSlot],
    ) -> None:
        """Record that every outcome's output is this condition's one output stuff, for the graph.

        The shared stuff is the last outcome's, which the steps after the condition already read.
        Only a stuff minted inside the condition is merged: an outcome handing back a stuff it was
        given would otherwise drag that stuff's own producer into the condition's result. When the
        merged outcomes write or declare different concepts or multiplicities, the shared stuff is
        typed by this condition's declared output, the one typing that covers them all. The
        declarations count because an outcome's stuff can stand for several: a nested condition
        hands back only its last outcome's stuff, while its declaration covers all of them. A
        record carrying a typing and no merged digest is still left when the outcomes already
        share the stuff code, as under a batch that gives its branch its own stuff code.

        Args:
            job_metadata: The condition's job metadata, whose trace context names its graph node.
            pipe_run_params: The condition's run params, carrying the invocation's output multiplicity.
            received_stuff_codes: The stuff codes in the memory the condition received.
            outcome_slots: What each outcome left in the slot and what it declares, in run order.
        """
        trace_context = job_metadata.trace_context
        if trace_context is None or not trace_context.emit_graph_events or trace_context.parent_node_id is None:
            return
        tracer_manager = GraphTracerManager.get_instance()
        if tracer_manager is None or not outcome_slots:
            return
        shared_slot = outcome_slots[-1]
        shared_stuff = shared_slot.stuff
        if shared_stuff is None or shared_stuff.stuff_code in received_stuff_codes:
            return
        # The outcomes that wrote a stuff minted inside the condition. Their stuffs can already carry
        # the shared digest: a condition run as a batch's branch is given the branch's stuff code,
        # which every outcome mints under, so only the typing is left to record.
        merging_slots = [slot for slot in outcome_slots[:-1] if slot.stuff is not None and slot.stuff.stuff_code not in received_stuff_codes]
        if not merging_slots:
            return
        merging_slots.append(shared_slot)
        merged_digests = sorted(
            {slot.stuff.stuff_code for slot in merging_slots if slot.stuff is not None and slot.stuff.stuff_code != shared_stuff.stuff_code}
        )

        shared_typing: ConditionOutputTyping | None = None
        if len({slot.written_typing for slot in merging_slots}) > 1 or len({slot.declared_typing for slot in merging_slots}) > 1:
            multiplicity_resolution = output_multiplicity_to_apply(
                base_multiplicity=self.output.multiplicity,
                override_multiplicity=pipe_run_params.output_multiplicity,
            )
            shared_typing = ConditionOutputTyping(
                concept=self.output.concept.code,
                multiplicity=True if multiplicity_resolution.is_multiple_outputs_enabled else None,
            )

        if not merged_digests and shared_typing is None:
            return

        tracer_manager.register_condition_output_merge(
            lookup_key=trace_context.lookup_key,
            merge=ConditionOutputMerge(
                condition_node_id=trace_context.parent_node_id,
                shared_digest=shared_stuff.stuff_code,
                merged_digests=merged_digests,
                shared_typing=shared_typing,
            ),
        )

    def _record_declared_absent_output(self, *, working_memory: WorkingMemory, output_name: str | None, reason: str) -> None:
        """Resolve this pipe's declared output as a declared-absent record (the `continue` arm)."""
        record = AbsenceRecord(
            variable_name=output_name or MAIN_STUFF_NAME,
            kind=AbsenceKind.DECLARED_ABSENT,
            reason=reason,
            producing_pipe=self.code,
        )
        working_memory.record_new_main_absence(record)
