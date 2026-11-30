import pytest
from pydantic import ValidationError
from pytest_mock import MockerFixture

from pipelex.cogt.doc_gen.doc_gen_worker_abstract import DocGenWorkerAbstract
from pipelex.cogt.doc_gen.template_field_reads import TemplateFieldReads, field_path_segments, uncovered_field_paths


def _reads(*paths: str) -> TemplateFieldReads:
    return TemplateFieldReads(paths=frozenset(paths))


class TestFieldPathSegments:
    @pytest.mark.parametrize(
        ("path", "expected"),
        [
            ("letter", ("letter",)),
            ("invoice.customer.name", ("invoice", "customer", "name")),
            ("invoice.line_items[].amount", ("invoice", "line_items", "[]", "amount")),
            ("invoices[].number", ("invoices", "[]", "number")),
            ("matrix[][]", ("matrix", "[]", "[]")),
        ],
    )
    def test_a_field_path_splits_into_its_segments(self, path: str, expected: tuple[str, ...]) -> None:
        assert field_path_segments(path=path) == expected

    @pytest.mark.parametrize("path", ["", "invoice.", ".invoice", "invoice..number", "[]", "invoice.[]", "Invoice Customer", "line-items", "a[0]"])
    def test_what_is_not_a_field_path_has_no_segments(self, path: str) -> None:
        assert field_path_segments(path=path) is None


class TestTemplateFieldReads:
    def test_a_malformed_path_is_refused(self) -> None:
        with pytest.raises(ValidationError, match=r"field paths: 'InvoiceCustomerName '\. "):
            _reads("invoice.number", "InvoiceCustomerName ")

    def test_no_path_is_a_template_reading_nothing(self) -> None:
        assert _reads().paths == frozenset()


class TestUncoveredFieldPaths:
    @pytest.mark.parametrize(
        ("required", "reads", "expected"),
        [
            pytest.param(["invoice.number", "invoice.customer"], _reads(), ["invoice.customer", "invoice.number"], id="a_shell_reads_nothing"),
            pytest.param(["invoice.number"], _reads("invoice.number"), [], id="equal"),
            pytest.param(["invoice.number"], _reads("invoice.number", "invoice.total", "signature"), [], id="superset"),
            pytest.param(["invoice.number", "invoice.customer"], _reads("invoice.number"), ["invoice.customer"], id="missing_one"),
            pytest.param(["invoice"], _reads("invoice.number"), [], id="a_path_under_an_input_reads_the_input"),
            pytest.param(["invoice.line_items"], _reads("invoice.line_items[].amount"), [], id="an_item_field_reads_the_list"),
            pytest.param(
                ["invoice.line_items[].amount"], _reads("invoice.line_items"), ["invoice.line_items[].amount"], id="a_list_misses_its_items"
            ),
            pytest.param(["invoice.number"], _reads("invoice"), ["invoice.number"], id="an_input_misses_its_fields"),
            pytest.param(["invoice.num"], _reads("invoice.number"), ["invoice.num"], id="a_name_prefix_is_no_path_prefix"),
            pytest.param([], _reads(), [], id="nothing_required"),
        ],
    )
    def test_coverage(self, required: list[str], reads: TemplateFieldReads, expected: list[str]) -> None:
        assert uncovered_field_paths(required=required, reads=reads) == expected


class TestDefaultWorker:
    def test_a_worker_says_nothing_of_what_a_template_reads_by_default(self, mocker: MockerFixture) -> None:
        """The default leaves the coverage unknown, so an engine that does not report never lets a bound file print."""
        worker = mocker.MagicMock(spec=DocGenWorkerAbstract)
        assert DocGenWorkerAbstract.read_template_fields(worker, request=mocker.MagicMock()) is None
