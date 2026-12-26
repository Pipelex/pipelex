import pytest

from pipelex.libraries.contract_match import contracts_match
from pipelex.pipe_machinery.pipe_blueprint import PipeBlueprint


class ConcretePipeBlueprint(PipeBlueprint):
    pass


def _make_blueprint(*, inputs: dict[str, str] | None = None, output: str = "Text") -> ConcretePipeBlueprint:
    return ConcretePipeBlueprint(
        type="PipeLLM",
        pipe_category="PipeOperator",
        description="contract match test pipe",
        inputs=inputs,
        output=output,
    )


class TestContractsMatchPresenceMarkers:
    """Contract canonicalization compares presence markers (D5) on top of concept identity + multiplicity."""

    def test_equivalent_spellings_with_same_marker_match(self):
        existing = _make_blueprint(inputs={"brief": "Brief?"}, output="native.Text?")
        incoming = _make_blueprint(inputs={"brief": "thisdomain.Brief?"}, output="Text?")
        assert contracts_match(existing=existing, incoming=incoming, domain_code="thisdomain")

    @pytest.mark.parametrize(
        ("existing_spec", "incoming_spec"),
        [
            ("Brief", "Brief?"),
            ("Brief?", "Brief"),
            ("Brief!", "Brief?"),
            ("Brief!", "Brief"),
        ],
    )
    def test_differing_input_markers_do_not_match(self, existing_spec: str, incoming_spec: str):
        existing = _make_blueprint(inputs={"brief": existing_spec})
        incoming = _make_blueprint(inputs={"brief": incoming_spec})
        assert not contracts_match(existing=existing, incoming=incoming, domain_code="thisdomain")

    @pytest.mark.parametrize(
        ("existing_output", "incoming_output"),
        [
            pytest.param("Brief?", "Brief", id="differing-presence-markers"),
            # `[]` and `[1]` compare as text, never conflated.
            pytest.param("Brief[]", "Brief[1]", id="list-against-a-count-of-one"),
            # Collapsing the count must not swallow the presence marker beside it.
            pytest.param("Brief[1]?", "Brief", id="a-count-of-one-keeps-its-marker"),
        ],
    )
    def test_differing_output_specs_do_not_match(self, existing_output: str, incoming_output: str):
        existing = _make_blueprint(output=existing_output)
        incoming = _make_blueprint(output=incoming_output)
        assert not contracts_match(existing=existing, incoming=incoming, domain_code="thisdomain")

    def test_a_fixed_count_of_one_matches_the_bare_spelling(self):
        """`Brief[1]` and `Brief` denote the same slot, so a header and its definition may spell it either way.

        The suffix is compared as text here rather than parsed (`True == 1` would conflate `[]` with a
        count), so the `[1]`-is-single ruling has to be applied to the text too.
        """
        existing = _make_blueprint(output="Brief")
        incoming = _make_blueprint(output="Brief[1]")
        assert contracts_match(existing=existing, incoming=incoming, domain_code="thisdomain")
