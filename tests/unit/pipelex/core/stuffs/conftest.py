import pytest

from pipelex.core.stuffs.stuff_template_set import STUFF_TEMPLATE_SET
from pipelex.tools.jinja2.jinja2_template_loader import TemplateLoader
from pipelex.tools.jinja2.jinja2_template_registry import TemplateRegistry


@pytest.fixture
def stuff_templates() -> None:
    """Load the stuff template set, and it alone, into a cleared registry."""
    TemplateRegistry.clear()
    TemplateLoader.reset()
    stuff_name, stuff_package, stuff_templates = STUFF_TEMPLATE_SET
    TemplateLoader.register_set(
        name=stuff_name,
        package=stuff_package,
        templates=stuff_templates,
    )
    TemplateLoader.load("stuff")
