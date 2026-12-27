"""What validating and running a bundle say of a concept refining a method package's concept.

The package is installed in an isolated store, so nothing reaches the network.
"""

from pathlib import Path

import pytest
from mthds.protocol.problem.registry import CoreCode
from pytest_mock import MockerFixture

from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.runner import PipelexMTHDSProtocol
from pipelex.pipeline.validate_bundle import validate_bundle
from pipelex.system.pipe_run_mode import PipeRunMode
from pipelex.validation_error_types import PipeValidationErrorType
from tests.integration.pipelex.libraries.cases import AddressRefinesCases
from tests.integration.pipelex.libraries.installed_packages import install_shipped_packages, isolate_installed_methods

ALIAS = AddressRefinesCases.DEP_ALIAS


@pytest.mark.asyncio(loop_scope="class")
class TestCrossPackageRefinesVerdicts:
    async def test_the_inherited_fields_are_read_by_the_dry_run(self, tmp_path: Path, mocker: MockerFixture) -> None:
        install_shipped_packages(root=tmp_path, mocker=mocker)

        result = await validate_bundle(mthds_contents=[AddressRefinesCases.refining_and_calling()])

        assert result.dry_run_result
        assert all(output.status.is_success for output in result.dry_run_result.values())

    async def test_a_binding_step_reads_an_inherited_field(self, tmp_path: Path, mocker: MockerFixture) -> None:
        """Run live, with no model call: the binding step and the template both read the total the content holds."""
        install_shipped_packages(root=tmp_path, mocker=mocker)

        result = await PipelexMTHDSProtocol(pipe_run_mode=PipeRunMode.LIVE).execute(
            pipe_code="pkg_test_taxes.pkg_test_read_taxed_invoice",
            mthds_contents=[AddressRefinesCases.refining_and_calling()],
            inputs={"taxed": {"concept": "pkg_test_taxes.PkgTestTaxedInvoice", "content": {"total": 1250.5}}},
        )

        assert result.pipe_output.main_stuff.as_text.require_text() == "1250.5 of 1250.5"

    @pytest.mark.parametrize(
        ("refines", "expected_in_message"),
        [
            pytest.param("invoicing_dep->pkg_test_invoicing.PkgTestInvoice", "is not a package address", id="short-alias"),
            pytest.param(f"{ALIAS}->pkg_test_invoicing.PkgTestReceipt", "declares no concept", id="concept-the-package-lacks"),
            pytest.param(f"{ALIAS}->native.Text", "declares no concept", id="native-concept"),
            pytest.param(f"{ALIAS}->native.Anything", "declares no concept", id="native-concept-without-a-class"),
            pytest.param(f"{ALIAS}->PkgTestInvoice", "is named with its domain", id="no-domain"),
        ],
    )
    async def test_a_refines_that_resolves_to_nothing_is_refused_where_it_is_written(
        self, tmp_path: Path, mocker: MockerFixture, refines: str, expected_in_message: str
    ) -> None:
        install_shipped_packages(root=tmp_path, mocker=mocker)

        with pytest.raises(ValidateBundleError) as exc_info:
            await validate_bundle(
                mthds_contents=[AddressRefinesCases.consumer_refining(refines=refines)], mthds_sources=[AddressRefinesCases.CONSUMER_SOURCE]
            )

        (item,) = exc_info.value.validation_error_items()
        assert item.error_type == PipeValidationErrorType.UNRESOLVED_CONCEPT
        assert item.concept_code == "PkgTestTaxedInvoice"
        assert item.field_path == "concept.PkgTestTaxedInvoice.refines"
        assert item.source == AddressRefinesCases.CONSUMER_SOURCE
        assert expected_in_message in item.message
        (problem_item,) = exc_info.value.problem_items() or []
        assert problem_item.code == CoreCode.METHOD_CONCEPT_UNRESOLVED
        assert problem_item.location is not None
        assert problem_item.location.field == "concept.PkgTestTaxedInvoice.refines"
        assert problem_item.location.file == AddressRefinesCases.CONSUMER_SOURCE
        assert problem_item.params is not None
        assert problem_item.params.as_wire()["concept"] == refines

    @pytest.mark.parametrize(
        ("consumer", "expected_field_path", "expected_concept_code"),
        [
            pytest.param(AddressRefinesCases.refining_only(), "concept.PkgTestTaxedInvoice.refines", "PkgTestTaxedInvoice", id="refines"),
            pytest.param(
                AddressRefinesCases.STRUCTURE_FIELD_ONLY,
                "concept.PkgTestTaxFile.structure.invoice.concept_ref",
                "PkgTestTaxFile",
                id="structure-field",
            ),
        ],
    )
    async def test_a_package_that_resolves_nowhere_is_refused_where_a_concept_ref_first_names_it(
        self,
        tmp_path: Path,
        mocker: MockerFixture,
        consumer: str,
        expected_field_path: str,
        expected_concept_code: str,
    ) -> None:
        isolate_installed_methods(mocker=mocker, root=tmp_path)

        with pytest.raises(ValidateBundleError) as exc_info:
            await validate_bundle(mthds_contents=[consumer], mthds_sources=[AddressRefinesCases.CONSUMER_SOURCE])

        (item,) = exc_info.value.validation_error_items()
        assert item.error_type == PipeValidationErrorType.UNRESOLVED_PACKAGE_DEPENDENCY
        assert item.field_path == expected_field_path
        assert item.concept_code == expected_concept_code
        assert item.pipe_code is None
        assert item.source == AddressRefinesCases.CONSUMER_SOURCE
        (problem_item,) = exc_info.value.problem_items() or []
        assert problem_item.code == CoreCode.METHOD_DEPENDENCY_MISSING
        assert problem_item.params is not None
        assert problem_item.params.as_wire()["name"] == ALIAS
        assert problem_item.location is not None
        assert problem_item.location.field == expected_field_path
