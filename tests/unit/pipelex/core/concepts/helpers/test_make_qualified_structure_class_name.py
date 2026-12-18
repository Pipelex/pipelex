import re

import pytest

from pipelex.core.concepts.helpers import make_qualified_structure_class_name


class TestMakeQualifiedStructureClassName:
    @pytest.mark.parametrize(
        ("topic", "domain_code", "expected_class_name"),
        [
            ("no dot", "legal", "legal__Result"),
            ("no dot, with an underscore", "legal_contracts", "legal_contracts__Result"),
            ("one dot", "legal.contracts", "legal_Contracts__Result"),
            ("several dots", "legal.contracts.shareholder", "legal_Contracts_Shareholder__Result"),
            ("segments holding underscores", "legal_tools.contract_review", "legal_tools_Contract_review__Result"),
            ("segments holding digits", "v2.part_3b", "v2_Part_3b__Result"),
            ("one-letter segments", "a.b.c", "a_B_C__Result"),
        ],
    )
    def test_qualified_name(self, topic: str, domain_code: str, expected_class_name: str) -> None:
        class_name = make_qualified_structure_class_name(domain_code=domain_code, concept_code="Result")

        assert class_name == expected_class_name, topic
        assert class_name.isidentifier()
        assert re.fullmatch(r"[A-Za-z0-9_]+", class_name)

    def test_domains_differing_only_by_dots_and_underscores_keep_distinct_names(self) -> None:
        domain_codes = ["a.b", "a_b", "a__b", "a_.b", "a.b_", "a.b.c", "a.b_c", "a_b.c", "a_b_c"]

        class_names = {
            domain_code: make_qualified_structure_class_name(domain_code=domain_code, concept_code="Result") for domain_code in domain_codes
        }

        assert class_names["a.b"] == "a_B__Result"
        assert class_names["a_b"] == "a_b__Result"
        assert class_names["a__b"] == "a__b__Result"
        assert class_names["a_.b"] == "a__B__Result"
        assert len(set(class_names.values())) == len(domain_codes)

    def test_the_concept_code_is_kept_as_written(self) -> None:
        assert (
            make_qualified_structure_class_name(domain_code="legal.contracts", concept_code="NonCompeteClause") == "legal_Contracts__NonCompeteClause"
        )
