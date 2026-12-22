from pipelex.codegen.emitters.naming import allocate_ts_type_names, python_class_name
from pipelex.codegen.resolved_concepts import ResolvedConcept, ResolvedLibrary


def _resolved_concept(*, domain: str, code: str, needs_qualification: bool = False) -> ResolvedConcept:
    return ResolvedConcept(
        concept_ref=f"{domain}.{code}",
        domain=domain,
        code=code,
        description=f"{code} concept",
        is_native=False,
        needs_qualification=needs_qualification,
        base_ref=None,
        fields=[],
        structureless=False,
        imprecision_reason=None,
        opaque_python_class=None,
    )


class TestNaming:
    """Unit tests for the shared name-derivation rules (see the codegen spec)."""

    def test_python_class_name_qualified_on_collision(self):
        # The runtime seed uses a double underscore, with each dot of the domain written as an underscore and a capital.
        assert python_class_name(domain="alpha", code="Result", needs_qualification=True) == "alpha__Result"
        assert python_class_name(domain="legal.contracts", code="Result", needs_qualification=True) == "legal_Contracts__Result"

    def test_ts_name_allocation_preserves_bare_name_over_qualified_collision(self):
        library = ResolvedLibrary(
            mthds_version="0.1.0",
            concepts=[
                _resolved_concept(domain="alpha", code="Result", needs_qualification=True),
                _resolved_concept(domain="other", code="AlphaResult"),
                _resolved_concept(domain="other", code="AlphaResult2"),
            ],
        )

        assert allocate_ts_type_names(library) == {
            "alpha.Result": "AlphaResult3",
            "other.AlphaResult": "AlphaResult",
            "other.AlphaResult2": "AlphaResult2",
        }

    def test_a_suffixed_ts_name_leaves_an_authored_schema_code_alone(self):
        """A suffix whose derived schema identifier is another concept's own code is skipped, so that concept keeps its code.

        `Foo` takes `FooSchema`, so the concept `FooSchema` needs a suffix, and `FooSchema2` would take `FooSchema2Schema`.
        """
        library = ResolvedLibrary(
            mthds_version="0.1.0",
            concepts=[
                _resolved_concept(domain="demo", code="Foo"),
                _resolved_concept(domain="demo", code="FooSchema"),
                _resolved_concept(domain="demo", code="FooSchema2Schema"),
            ],
        )

        assert allocate_ts_type_names(library) == {
            "demo.Foo": "Foo",
            "demo.FooSchema": "FooSchema3",
            "demo.FooSchema2Schema": "FooSchema2Schema",
        }
