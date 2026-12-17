from collections.abc import Callable
from datetime import date, time
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from pipelex.codegen.emitters.python_pydantic import emit_python_pydantic
from pipelex.codegen.emitters.python_structures import emit_python_structures
from pipelex.codegen.emitters.target import EmittedFile
from pipelex.codegen.resolved_concepts import ResolvedLibrary, resolve_concepts_from_crate
from pipelex.core.concepts.concept_structure_blueprint import ConceptStructureBlueprint
from pipelex.libraries.library_crate import LibraryCrate
from tests.unit.pipelex.codegen.cases import ShadowingFieldCase, ShadowingFieldCases
from tests.unit.pipelex.codegen.conftest import load_generated_module, shadowing_library

_EMITTERS: list[tuple[str, Callable[[ResolvedLibrary], list[EmittedFile]]]] = [
    ("python-structures", emit_python_structures),
    ("python-pydantic", emit_python_pydantic),
]


def _load(*, emit: Callable[[ResolvedLibrary], list[EmittedFile]], library: ResolvedLibrary, tmp_path: Path, name: str) -> tuple[str, Any]:
    content = emit(library)[0].content
    return content, load_generated_module(content, tmp_path=tmp_path, name=name)


def _assert_holds_and_round_trips(*, generated_class: type[BaseModel], case: ShadowingFieldCase) -> None:
    instance = generated_class.model_validate(case.payload)
    assert instance.model_dump(mode="json") == case.expected_dump
    assert generated_class.model_validate(instance.model_dump(mode="json")) == instance
    assert generated_class.model_validate_json(instance.model_dump_json()) == instance


@pytest.mark.parametrize(("target", "emit"), _EMITTERS)
class TestPythonEmittersShadowingFields:
    def test_a_field_named_like_its_temporal_type_imports_and_validates(
        self, target: str, emit: Callable[[ResolvedLibrary], list[EmittedFile]], tmp_path: Path
    ):
        """The reported shape: `date`, `time` and `datetime` fields of those types, and the fields after them, import and hold their values."""
        case = ShadowingFieldCases.TEMPORAL
        content, module = _load(
            emit=emit, library=shadowing_library(case), tmp_path=tmp_path, name=f"gen_shadowing_temporal_{target.replace('-', '_')}"
        )

        assert "from datetime import date as _date" in content
        assert "from datetime import datetime as _datetime" in content
        assert "from datetime import time as _time" in content
        assert "    date: " in content
        assert "date: date" not in content
        assert '_date.fromisoformat("2026-12-18")' in content
        _assert_holds_and_round_trips(generated_class=getattr(module, case.concept_code), case=case)

    # A field named `dict` also shadows pydantic's deprecated `BaseModel.dict`, which pydantic warns about; that is not
    # what this test is about.
    @pytest.mark.filterwarnings('ignore:Field name "dict" in .* shadows an attribute in parent:UserWarning')
    @pytest.mark.parametrize("case", [ShadowingFieldCases.PARTLY_SHADOWING, *ShadowingFieldCases.READ_NAME_CASES], ids=lambda case: case.concept_code)
    def test_a_field_named_like_a_name_the_class_body_reads_imports_and_validates(
        self, target: str, emit: Callable[[ResolvedLibrary], list[EmittedFile]], case: ShadowingFieldCase, tmp_path: Path
    ):
        """A field named like a builtin, a `typing` or `pydantic` helper or a Pipelex class the module reads imports and holds its values."""
        _content, module = _load(
            emit=emit, library=shadowing_library(case), tmp_path=tmp_path, name=f"gen_shadowing_{case.concept_code}_{target.replace('-', '_')}"
        )

        generated_class = getattr(module, case.concept_code)
        assert list(generated_class.model_fields) == list(case.structure)
        _assert_holds_and_round_trips(generated_class=generated_class, case=case)

    @pytest.mark.parametrize("class_name", ShadowingFieldCases.CLASS_NAMES)
    def test_a_concept_named_like_a_name_the_module_imports_leaves_the_classes_after_it_intact(
        self, target: str, emit: Callable[[ResolvedLibrary], list[EmittedFile]], class_name: str, tmp_path: Path
    ):
        """A concept `Field` or `BaseModel` rebinds that name for the classes after it, which still read the imported one."""
        named_concept = ShadowingFieldCase(
            concept_code=class_name,
            structure={"label": ConceptStructureBlueprint.model_validate({"description": "The label", "type": "text", "required": True})},
            payload={"label": "value"},
            expected_dump={"label": "value"},
        )
        readers = [ShadowingFieldCases.CLASS_NAME_READER, ShadowingFieldCases.OPAQUE_CLASS_NAME_READER]
        _content, module = _load(
            emit=emit,
            library=shadowing_library(named_concept, *readers),
            tmp_path=tmp_path,
            name=f"gen_class_named_{class_name}_{target.replace('-', '_')}",
        )

        for case in [named_concept, *readers]:
            _assert_holds_and_round_trips(generated_class=getattr(module, case.concept_code), case=case)
        reader_fields = getattr(module, ShadowingFieldCases.CLASS_NAME_READER.concept_code).model_fields
        assert list(reader_fields) == list(ShadowingFieldCases.CLASS_NAME_READER.structure)
        assert {reader_field.description for reader_field in reader_fields.values()} == {"A field"}

    def test_every_native_concept_projects_into_an_importable_module(
        self, target: str, emit: Callable[[ResolvedLibrary], list[EmittedFile]], tmp_path: Path
    ):
        """A structure referring to every native imports, the native `Date` included, whose `date` and `time` fields read those types."""
        case = ShadowingFieldCases.EVERY_NATIVE
        _content, module = _load(emit=emit, library=shadowing_library(case), tmp_path=tmp_path, name=f"gen_every_native_{target.replace('-', '_')}")

        instance = module.EveryNative.model_validate(case.payload)
        assert instance.date_value.date == date(2026, 12, 17)
        assert instance.date_value.time == time(9, 30)
        assert list(module.EveryNative.model_fields) == list(case.structure)

    def test_a_module_whose_fields_shadow_nothing_keeps_its_plain_imports(
        self, target: str, emit: Callable[[ResolvedLibrary], list[EmittedFile]], temporal_defaults_crate: LibraryCrate
    ):
        """No name is aliased unless a field or a class of the module is named like it, so an ordinary module is written as before."""
        content = emit(resolve_concepts_from_crate(temporal_defaults_crate))[0].content

        assert "from datetime import date, datetime, time" in content, target
        assert " as _" not in content
