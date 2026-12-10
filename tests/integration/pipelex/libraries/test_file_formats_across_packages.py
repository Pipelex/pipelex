"""A dependency's `file_formats` are judged and resolved in its own package: its contract facts are checked as the main
crate's are, a consumer's slot typed by one of its file concepts is judged as a file site, and a field its structured
concept holds keeps the formats of the package's own concept.
"""

from pathlib import Path

import pytest
from mthds.protocol.file_formats import FileFormat
from mthds.protocol.input_form import DocumentField, ObjectField
from pytest_mock import MockerFixture

from pipelex.core.concepts.file_format_fields import FileFormatField
from pipelex.interpreter_hub import get_library_manager, scoped_current_library
from pipelex.libraries.concept.exceptions import ConceptLibraryError
from pipelex.pipeline.input_form import build_input_form
from tests.integration.pipelex.libraries.installed_packages import install_package, isolate_installed_methods, write_consumer

_ALIAS = "github.com/invented/formats-lib/formats"
_MANIFEST = """[package]
name        = "formats"
address     = "github.com/invented/formats-lib"
version     = "1.0.0"
description = "An invented package stating file formats"

[exports.formats_dep]
pipes = ["entry"]
"""
_DEPENDENCY = """domain      = "formats_dep"
description = "The dependency's concepts"

[concept.Contract]
description  = "A contract, as a PDF"
refines      = "Document"
file_formats = ["pdf"]

[concept.Scan]
description = "A scanned page"
refines     = "Image"

[concept.Claim]
description = "A claim holding a contract"

[concept.Claim.structure]
contract = { type = "concept", concept_ref = "Contract", description = "The contract", required = true }

[pipe.entry]
type        = "PipeLLM"
description = "The package's entry"
inputs      = { data = "Text" }
output      = "Text"
prompt      = "Read: $data"
"""
_DEPENDENCY_WIDENING = _DEPENDENCY.replace(
    '[concept.Scan]\ndescription = "A scanned page"\nrefines     = "Image"\n',
    '[concept.Scan]\ndescription = "A scanned page"\nrefines     = "Image"\n\n'
    '[concept.SignedContract]\ndescription  = "A signed contract"\nrefines      = "Contract"\nfile_formats = ["pdf", "docx"]\n',
)
_CALL_THE_PACKAGE = f"""
[pipe.call_the_package]
type        = "PipeSequence"
description = "Call the package, which loads it"
inputs      = {{ data = "Text" }}
output      = "Text"
steps       = [{{ pipe = "{_ALIAS}->formats_dep.entry", result = "out" }}]
"""
_CONSUMER_BODY = f"""domain      = "formats_dep"
description = "A consumer whose own contract, in the dependency's domain name, takes any document"

[concept.Contract]
description = "The consumer's own contract"
refines     = "Document"

[concept.LocalClaim]
description = "A claim refining the dependency's"
refines     = "{_ALIAS}->formats_dep.Claim"

[pipe.read_claim]
type        = "PipeCompose"
description = "Read the claim"
inputs      = {{ claim = "LocalClaim" }}
output      = "Text"
template    = "{{{{ claim.contract.url }}}}"
"""
_CONSUMER = _CONSUMER_BODY + _CALL_THE_PACKAGE
_CONSUMER_FIELD_OF_ANOTHER_CLASS_BODY = f"""domain      = "formats_consumer"
description = "A consumer listing an audio format on a field holding the dependency's image"

[concept.Folder]
description = "A folder holding a scan"

[concept.Folder.structure]
scan = {{ type = "concept", concept_ref = "{_ALIAS}->formats_dep.Scan", description = "The scan", file_formats = ["mp3"] }}
"""
_CONSUMER_FIELD_OF_ANOTHER_CLASS = _CONSUMER_FIELD_OF_ANOTHER_CLASS_BODY + _CALL_THE_PACKAGE
_CONSUMER_FIELD_OF_ITS_CLASS = _CONSUMER_FIELD_OF_ANOTHER_CLASS.replace('file_formats = ["mp3"]', 'file_formats = ["png"]')


def _claim_slot_file_fields(*, tmp_path: Path, mocker: MockerFixture, dependency: str, consumer: str) -> dict[str, FileFormatField] | None:
    """Load the consumer and its dependency, and return the file fields the consumer's `claim` slot carries, if it has one."""
    isolate_installed_methods(mocker=mocker, root=tmp_path)
    install_package(root=tmp_path, method_name="formats", manifest=_MANIFEST, bundles={"formats_dep.mthds": dependency})
    files = write_consumer(root=tmp_path, bundles={"consumer.mthds": consumer})
    manager = get_library_manager()
    library_id, library = manager.open_library()
    try:
        manager.load_libraries(library_id=library_id, library_file_paths=files)
        pipe = library.pipe_library.get_optional_pipe("formats_dep.read_claim")
        return pipe.inputs.root["claim"].file_format_fields if pipe is not None else None
    finally:
        manager.teardown(library_id=library_id)


@pytest.mark.asyncio(loop_scope="class")
class TestFileFormatsAcrossPackages:
    async def test_a_dependency_s_field_keeps_its_own_package_s_formats(self, tmp_path: Path, mocker: MockerFixture) -> None:
        """The consumer declares a `formats_dep.Contract` taking any document: the `contract` field its `LocalClaim`
        inherits from the dependency's `Claim` still holds the package's PDF-only contract, and the slot carries that to
        its checks.
        """
        file_fields = _claim_slot_file_fields(tmp_path=tmp_path, mocker=mocker, dependency=_DEPENDENCY, consumer=_CONSUMER)
        assert file_fields == {"contract": FileFormatField(formats=["pdf"], fields=None)}

    async def test_a_dependency_s_contract_facts_are_judged_as_the_main_crate_s(self, tmp_path: Path, mocker: MockerFixture) -> None:
        """A refinement widening its base's list is refused in a dependency as it is in the main crate, located in the
        package's own file.
        """
        with pytest.raises(ConceptLibraryError) as raised:
            _claim_slot_file_fields(tmp_path=tmp_path, mocker=mocker, dependency=_DEPENDENCY_WIDENING, consumer=_CONSUMER)
        assert "SignedContract" in str(raised.value)
        assert "file_formats" in str(raised.value)

    async def test_a_field_typed_by_a_dependency_s_file_concept_is_judged_as_a_file_site(self, tmp_path: Path, mocker: MockerFixture) -> None:
        """The dependency's `Scan` refines `Image`: an audio token on a field holding it is of the wrong class."""
        with pytest.raises(ConceptLibraryError) as raised:
            _claim_slot_file_fields(tmp_path=tmp_path, mocker=mocker, dependency=_DEPENDENCY, consumer=_CONSUMER_FIELD_OF_ANOTHER_CLASS)
        assert "mp3" in str(raised.value)

    async def test_a_field_typed_by_a_dependency_s_image_takes_an_image_format(self, tmp_path: Path, mocker: MockerFixture) -> None:
        """The same field listing `png` loads: the dependency's concept is known to hold an image."""
        assert _claim_slot_file_fields(tmp_path=tmp_path, mocker=mocker, dependency=_DEPENDENCY, consumer=_CONSUMER_FIELD_OF_ITS_CLASS) is None


_DEPENDENCY_READING_ITS_CONTRACT = (
    _DEPENDENCY.replace('pipes = ["entry"]', 'pipes = ["entry", "read_contract"]')
    + """
[pipe.read_contract]
type        = "PipeCompose"
description = "Read the package's contract"
inputs      = { contract = "Contract" }
output      = "Text"
template    = "{{ contract.url }}"
"""
)
_MANIFEST_READING_ITS_CONTRACT = _MANIFEST.replace('pipes = ["entry"]', 'pipes = ["entry", "read_contract"]')
_HOST_CONTRACT = """domain      = "formats_dep"
description = "A host batch declaring its own contract in the dependency's domain name, as a Word document"

[concept.Contract]
description  = "The host's own contract"
refines      = "Document"
file_formats = ["docx"]
"""


@pytest.mark.asyncio(loop_scope="class")
class TestDependencyPipeSpecsAcrossBatches:
    @pytest.mark.parametrize("is_host_contract_loaded_first", [True, False], ids=["host-batch-first", "dependency-first"])
    async def test_a_dependency_pipe_s_slot_takes_its_own_package_s_concept(
        self, tmp_path: Path, mocker: MockerFixture, is_host_contract_loaded_first: bool
    ) -> None:
        """A dependency's `read_contract` reads its own PDF-only `formats_dep.Contract`, whether or not a batch the host
        loaded before declares a `formats_dep.Contract` of its own taking Word documents.
        """
        isolate_installed_methods(mocker=mocker, root=tmp_path)
        install_package(
            root=tmp_path,
            method_name="formats",
            manifest=_MANIFEST_READING_ITS_CONTRACT,
            bundles={"formats_dep.mthds": _DEPENDENCY_READING_ITS_CONTRACT},
        )
        host_files = write_consumer(root=tmp_path, bundles={"host.mthds": _HOST_CONTRACT})
        caller_files = write_consumer(
            root=tmp_path,
            bundles={"caller.mthds": 'domain = "formats_caller"\ndescription = "Calls the package"\n' + _CALL_THE_PACKAGE},
        )
        manager = get_library_manager()
        library_id, library = manager.open_library()
        try:
            batches = [host_files, caller_files] if is_host_contract_loaded_first else [caller_files, host_files]
            for batch in batches:
                manager.load_libraries(library_id=library_id, library_file_paths=batch)
            dependency_pipe = library.pipe_library.get_optional_pipe(f"{_ALIAS}->formats_dep.read_contract")
            assert dependency_pipe is not None
            assert dependency_pipe.inputs.root["contract"].file_formats == ["pdf"]
        finally:
            manager.teardown(library_id=library_id)


_FORM_CONSUMER = f"""domain      = "formats_form"
description = "A consumer whose forms hold the dependency's PDF-only contract"

[concept.Folder]
description = "A folder holding the package's contract"

[concept.Folder.structure]
contract = {{ type = "concept", concept_ref = "{_ALIAS}->formats_dep.Contract", description = "The contract", required = true }}

[concept.LocalContract]
description = "A contract refining the package's"
refines     = "{_ALIAS}->formats_dep.Contract"

[pipe.read_folder]
type        = "PipeCompose"
description = "Read the folder"
inputs      = {{ folder = "Folder", local = "LocalContract" }}
output      = "Text"
template    = "{{{{ folder.contract.url }}}} {{{{ local.url }}}}"
"""


@pytest.mark.asyncio(loop_scope="class")
class TestFormDescriptorsOfADependencyConcept:
    @pytest.mark.parametrize("is_same_named_host_concept_declared", [False, True], ids=["no-host-contract", "host-contract-of-the-same-ref"])
    async def test_a_site_holding_a_dependency_s_pdf_only_concept_is_a_document_taking_pdf(
        self, tmp_path: Path, mocker: MockerFixture, is_same_named_host_concept_declared: bool
    ) -> None:
        """A field holding the package's PDF-only `Contract` and a slot typed by a host concept refining it are each a
        `document` node taking `pdf`, read from the package's own concept even beside a host `formats_dep.Contract`.
        """
        isolate_installed_methods(mocker=mocker, root=tmp_path)
        install_package(root=tmp_path, method_name="formats", manifest=_MANIFEST, bundles={"formats_dep.mthds": _DEPENDENCY})
        bundles = {"consumer.mthds": _FORM_CONSUMER + _CALL_THE_PACKAGE}
        if is_same_named_host_concept_declared:
            bundles["host.mthds"] = _HOST_CONTRACT
        files = write_consumer(root=tmp_path, bundles=bundles)
        manager = get_library_manager()
        library_id, library = manager.open_library()
        try:
            manager.load_libraries(library_id=library_id, library_file_paths=files)
            with scoped_current_library(library_id=library_id):
                pipe = library.pipe_library.get_required_pipe(pipe_code="formats_form.read_folder")
                descriptor = build_input_form([pipe])[pipe.pipe_ref]
        finally:
            manager.teardown(library_id=library_id)
        nodes = {node.name: node for node in descriptor.fields}
        folder = nodes["folder"]
        assert isinstance(folder, ObjectField)
        for node in (folder.fields[0], nodes["local"]):
            assert isinstance(node, DocumentField), node
            assert node.file_formats == [FileFormat.PDF]
