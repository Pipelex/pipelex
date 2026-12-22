"""Template guard-lint (D7): every template reference to a declared-optional input must be
guarded (`{% if var %}` block, inline `is defined` conditional, or `@?var`). An unguarded
reference is a typed validation error (`OPTIONAL_INPUT_UNGUARDED`) with the precise fix.
Covers PipeLLM prompts and system prompts, PipeCondition expressions, PipeCompose templates, the
template fields of a construct included, and PipeSearch and PipeImgGen prompts.
"""

from typing import Any, Callable

import pytest
from mthds.protocol.problem.registry import MethodOptionalUnhandledSite
from pydantic import ValidationError

from pipelex.mthds_parsing.handle_pipe_errors import extract_wrapped_pipe_validation_error
from pipelex.pipe_controllers.condition.pipe_condition_blueprint import PipeConditionBlueprint
from pipelex.pipe_machinery.pipe_abstract import PipeAbstract
from pipelex.pipe_machinery.pipe_blueprint import PipeBlueprint
from pipelex.pipe_machinery.pipe_factory import PipeFactory
from pipelex.pipe_operators.compose.pipe_compose import PipeCompose
from pipelex.pipe_operators.compose.pipe_compose_blueprint import PipeComposeBlueprint
from pipelex.pipe_operators.img_gen.pipe_img_gen_blueprint import PipeImgGenBlueprint
from pipelex.pipe_operators.llm.pipe_llm import PipeLLM
from pipelex.pipe_operators.llm.pipe_llm_blueprint import PipeLLMBlueprint
from pipelex.pipe_operators.search.pipe_search_blueprint import PipeSearchBlueprint
from pipelex.validation_error_types import PipeValidationErrorType

_DOMAIN_CODE = "test_optionals_guard_lint"


def _make_pipe_llm(*, prompt: str) -> PipeLLM:
    return PipeFactory[PipeLLM].make_from_blueprint(
        domain_code=_DOMAIN_CODE,
        pipe_code="guard_lint_llm",
        blueprint=PipeLLMBlueprint(
            description="Guard-lint test pipe",
            inputs={"contract": "Text", "assessment": "Text?"},
            output="Text",
            prompt=prompt,
        ),
    )


def _make_construct_compose(*, construct: dict[str, Any]) -> PipeCompose:
    return PipeFactory[PipeCompose].make_from_blueprint(
        domain_code=_DOMAIN_CODE,
        pipe_code="guard_lint_construct",
        blueprint=PipeComposeBlueprint.model_validate(
            {
                "description": "Construct over a maybe-absent slot",
                "inputs": {"destination": "Text", "maybe_note": "Text?"},
                "output": "Text",
                "construct": construct,
            }
        ),
    )


class TestOptionalGuardLint:
    # ---- PipeLLM prompts ----

    @pytest.mark.parametrize(
        ("topic", "prompt"),
        [
            ("at_optional_sigil", "Write a report.\n@contract\n@?assessment"),
            ("if_block", "Write a report.\n@contract\n{% if assessment %}Consider: {{ assessment }}{% endif %}"),
            ("if_defined_block", "Write a report.\n@contract\n{% if assessment is defined %}{{ assessment }}{% endif %}"),
            ("inline_cond", "Report ({{ 'with assessment' if assessment is defined else 'no assessment' }}).\n@contract"),
        ],
    )
    def test_guarded_prompts_are_accepted(self, topic: str, prompt: str, load_empty_library: Callable[[], None]):
        load_empty_library()
        pipe_llm = _make_pipe_llm(prompt=prompt)
        assert pipe_llm.code == "guard_lint_llm", f"{topic}: construction should pass the lint"

    @pytest.mark.parametrize(
        ("topic", "prompt"),
        [
            ("bare_interpolation", "Write a report.\n@contract\n{{ assessment }}"),
            ("deep_access", "Write a report.\n@contract\n{{ assessment.amount }}"),
            ("plain_at_sigil_on_optional", "Write a report.\n@contract\n@assessment"),
            ("else_branch_use", "@contract\n{% if assessment %}x{% else %}{{ assessment }}{% endif %}"),
        ],
    )
    def test_unguarded_prompts_are_rejected(self, topic: str, prompt: str, load_empty_library: Callable[[], None]):
        load_empty_library()
        with pytest.raises(ValidationError) as exc_info:
            _make_pipe_llm(prompt=prompt)
        wrapped = extract_wrapped_pipe_validation_error(exc_info.value.errors()[0])
        assert wrapped is not None, f"{topic}: expected a wrapped PipeValidationError"
        assert wrapped.error_type == PipeValidationErrorType.OPTIONAL_INPUT_UNGUARDED
        assert "assessment" in str(wrapped)
        # The fix is named precisely.
        assert "@?assessment" in str(wrapped) or "{% if assessment %}" in str(wrapped)

    # ---- PipeCompose construct template fields ----

    def test_an_optional_sigil_in_a_construct_template_is_accepted(self, load_empty_library: Callable[[], None]):
        load_empty_library()
        compose = _make_construct_compose(construct={"text": {"template": "To $destination\n@?maybe_note"}})
        assert compose.code == "guard_lint_construct"

    @pytest.mark.parametrize(
        ("topic", "construct", "field_path"),
        [
            ("dollar_sigil", {"text": {"template": "To $destination, note: $maybe_note"}}, "text"),
            ("plain_at_sigil", {"text": {"template": "To $destination\n@maybe_note"}}, "text"),
            ("deep_access", {"text": {"template": "To $destination, note: {{ maybe_note.text }}"}}, "text"),
            ("nested", {"text": {"from": "destination"}, "slip": {"text": {"template": "Note: $maybe_note"}}}, "slip.text"),
        ],
    )
    def test_unguarded_construct_templates_are_rejected(
        self, topic: str, construct: dict[str, Any], field_path: str, load_empty_library: Callable[[], None]
    ):
        load_empty_library()
        with pytest.raises(ValidationError) as exc_info:
            _make_construct_compose(construct=construct)
        wrapped = extract_wrapped_pipe_validation_error(exc_info.value.errors()[0])
        assert wrapped is not None, f"{topic}: expected a wrapped PipeValidationError"
        assert wrapped.error_type == PipeValidationErrorType.OPTIONAL_INPUT_UNGUARDED
        assert wrapped.given_params["input"] == "maybe_note"
        assert wrapped.given_params["site"] == MethodOptionalUnhandledSite.TEMPLATE
        # The message says which field of the construct holds the template, by its path from the construct's root.
        assert f"construct field '{field_path}'" in str(wrapped)

    # ---- Every pipe type that renders a template ----

    @pytest.mark.parametrize(
        ("template_label", "blueprint"),
        [
            pytest.param(
                "system_prompt",
                PipeLLMBlueprint(
                    description="Prompts over a maybe-absent slot, the system prompt unguarded",
                    inputs={"maybe_note": "Text?"},
                    output="Text",
                    prompt="Write a report.\n@?maybe_note",
                    system_prompt="You know: {{ maybe_note }}",
                ),
                id="llm-system-prompt",
            ),
            pytest.param(
                "expression",
                PipeConditionBlueprint(
                    description="Condition on a maybe-absent slot, unguarded",
                    inputs={"maybe_note": "Text?"},
                    output="Text?",
                    expression="maybe_note",
                    outcomes={"yes": "continue"},
                    default_outcome="continue",
                ),
                id="condition-expression",
            ),
            pytest.param(
                "template",
                PipeComposeBlueprint(
                    description="Compose over a maybe-absent slot, unguarded",
                    inputs={"maybe_note": "Text?"},
                    output="Text",
                    template="note: {{ maybe_note }}",
                ),
                id="compose-template",
            ),
            pytest.param(
                "prompt",
                PipeSearchBlueprint(
                    description="Search over a maybe-absent slot, unguarded",
                    inputs={"maybe_note": "Text?"},
                    output="SearchResult[]",
                    prompt="latest news about {{ maybe_note }}",
                ),
                id="search-prompt",
            ),
            pytest.param(
                "prompt",
                PipeImgGenBlueprint(
                    description="Image prompt over a maybe-absent slot, unguarded",
                    inputs={"maybe_note": "Text?"},
                    output="Image",
                    prompt="a landscape in the style of {{ maybe_note }}",
                ),
                id="img-gen-prompt",
            ),
        ],
    )
    def test_an_unguarded_optional_is_rejected_in_every_template(
        self, template_label: str, blueprint: PipeBlueprint, load_empty_library: Callable[[], None]
    ):
        load_empty_library()
        with pytest.raises(ValidationError) as exc_info:
            PipeFactory[PipeAbstract].make_from_blueprint(domain_code=_DOMAIN_CODE, pipe_code="guard_lint_unguarded", blueprint=blueprint)
        wrapped = extract_wrapped_pipe_validation_error(exc_info.value.errors()[0])
        assert wrapped is not None
        assert wrapped.error_type == PipeValidationErrorType.OPTIONAL_INPUT_UNGUARDED
        assert f"In the {template_label} of pipe" in str(wrapped)

    def test_escaped_dollar_literal_in_compose_is_not_a_false_positive(self, load_empty_library: Callable[[], None]):
        """Regression: `$$maybe_note` is an escaped literal `$maybe_note`, not a reference.

        PipeCompose must store its template in authored form so the guard-lint rewrites sigils
        exactly once. When PipeCompose stored the already-preprocessed template instead, the
        lint's own `rewrite_template_sigils` ran a second time and resurrected the escaped
        literal (`$$maybe_note` → `$maybe_note` → `{{ maybe_note|format() }}`), wrongly raising
        OPTIONAL_INPUT_UNGUARDED on a pipe whose only unguarded mention of the optional input is the literal.

        The template also reads the input under a guard, since a declared input no template reads is
        refused on its own account; the only reference outside the guard is the escaped literal.
        """
        load_empty_library()
        template = "The literal token is $$maybe_note here.{% if maybe_note %} Note: {{ maybe_note }}{% endif %}"
        compose = PipeFactory[PipeCompose].make_from_blueprint(
            domain_code=_DOMAIN_CODE,
            pipe_code="guard_lint_compose_escaped",
            blueprint=PipeComposeBlueprint(
                description="Compose whose template escapes a literal `$` before an optional input's name",
                inputs={"maybe_note": "Text?"},
                output="Text",
                template=template,
            ),
        )
        assert compose.code == "guard_lint_compose_escaped"
        # The stored template stays authored (escaped), so a single downstream rewrite keeps it literal.
        assert compose.template == template
