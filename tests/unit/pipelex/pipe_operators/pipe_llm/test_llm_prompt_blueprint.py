import pytest

from pipelex.cogt.templating.template_blueprint import TemplateBlueprint
from pipelex.pipe_operators.llm.llm_prompt_blueprint import LLMPromptBlueprint
from pipelex.tools.jinja2.template_category import TemplateCategory


def _template(*, source: str | None) -> TemplateBlueprint | None:
    return TemplateBlueprint(template=source, category=TemplateCategory.LLM_PROMPT) if source is not None else None


class TestLLMPromptBlueprintRequiredVariables:
    """`required_variables` names the root of every path either prompt reads, and no internal variable."""

    @pytest.mark.parametrize(
        ("topic", "prompt", "system_prompt", "expected"),
        [
            (
                "dotted_paths_in_prompt",
                "Process this marketing business document.\n@user_profile.department\n@doc_request.language\n",
                None,
                {"user_profile", "doc_request"},
            ),
            (
                "dotted_paths_in_system_prompt",
                None,
                "You are processing documents for $organization.name in $organization.region.",
                {"organization"},
            ),
            ("dotted_paths_in_both_prompts", "@request.content", "Context: $context.metadata.source", {"request", "context"}),
            (
                "roots_beside_dotted_paths",
                "Process $simple_var and $complex_object.nested.value\nAlso use $another_object.field",
                None,
                {"simple_var", "complex_object", "another_object"},
            ),
            ("one_root_read_by_several_paths", "Use $user.name and $user.email and $user.address.city", None, {"user"}),
            ("internal_variable", "$public_var and $_internal_var.field", None, {"public_var"}),
            ("place_holder", "$data and $place_holder", None, {"data"}),
        ],
    )
    def test_required_variables(self, topic: str, prompt: str | None, system_prompt: str | None, expected: set[str]):
        blueprint = LLMPromptBlueprint(prompt_blueprint=_template(source=prompt), system_prompt_blueprint=_template(source=system_prompt))

        assert blueprint.required_variables() == expected, topic
