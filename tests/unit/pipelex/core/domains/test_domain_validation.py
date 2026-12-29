import pytest
from pydantic import ValidationError

from pipelex.core.domains.domain_blueprint import DomainBlueprint
from pipelex.core.domains.exceptions import DomainCodeError
from pipelex.core.domains.validation import is_domain_code_valid, validate_declared_domain_code


class TestDomainValidation:
    """Test domain code validation including hierarchical dotted paths."""

    @pytest.mark.parametrize(
        ("code", "expected"),
        [
            # Single-segment domains
            ("legal", True),
            ("my_app", True),
            ("native", True),
            ("a", True),
            # Hierarchical domains
            ("legal.contracts", True),
            ("legal.contracts.shareholder", True),
            ("a.b.c", True),
            ("my_app.sub_domain", True),
            # Cross-package domain codes
            ("scoring_lib->scoring", True),
            ("my_lib->legal.contracts", True),
            ("alias->a.b.c", True),
            ("lib->native", True),
            # Cross-package with invalid remainder
            ("lib->Legal", False),
            ("lib->", False),
            ("lib->legal.", False),
            ("lib->.legal", False),
            ("lib->legal..contracts", False),
            # Cross-package with an address
            ("github.com/acme/scoring-lib/scoring->scoring", True),
            # One package prefix at most, whose alias is a plain alias or an address
            ("lib->other->legal", False),
            ("->legal", False),
            ("my lib->legal", False),
            ('"lib"->legal', False),
            ("lib\n->legal", False),
            # Invalid
            ("Legal", False),
            ("legal.", False),
            (".legal", False),
            ("legal..contracts", False),
            ("legal-contracts", False),
            ("", False),
            ("123abc", False),
            ("UPPER", False),
            ("legal.Contracts", False),
            ("legal.contracts.", False),
            (".legal.contracts", False),
            ("legal..contracts.shareholder", False),
        ],
    )
    def test_is_domain_code_valid(self, code: str, expected: bool):
        """Test domain code validation accepts hierarchical dotted paths."""
        assert is_domain_code_valid(code=code) == expected

    @pytest.mark.parametrize("code", ["legal", "legal.contracts"])
    def test_a_declared_domain_is_a_domain_of_its_own_package(self, code: str):
        validate_declared_domain_code(code=code)
        assert DomainBlueprint(code=code, description="Legal documents").code == code

    @pytest.mark.parametrize("code", ["lib->legal", "github.com/acme/legal-lib/legal->legal", "Legal"])
    def test_a_declared_domain_carries_no_package_prefix(self, code: str):
        with pytest.raises(DomainCodeError):
            validate_declared_domain_code(code=code)
        with pytest.raises(ValidationError):
            DomainBlueprint(code=code, description="Legal documents")
