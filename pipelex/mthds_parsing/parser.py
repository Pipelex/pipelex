from pathlib import Path
from typing import Any

from mthds.protocol.problem.registry import CoreCode
from pydantic import BaseModel, ValidationError

from pipelex.core.exceptions import PipelexBundleBlueprintValidationErrorData
from pipelex.core.method_trees.file_references import BundleFileOrigin, BundleValidationContext
from pipelex.mthds_parsing.bundle_elaborator import BundleElaborator
from pipelex.mthds_parsing.exceptions import BundleElaboratorError, MthdsParserError
from pipelex.mthds_parsing.pipelex_bundle_blueprint import PipelexBundleBlueprint
from pipelex.mthds_parsing.validation_error_categorizer import (
    PIPELEX_BUNDLE_BLUEPRINT_SOURCE_FIELD,
    categorize_blueprint_validation_error,
    make_raw_bundle_concept_resolver,
)
from pipelex.tools.misc.exceptions import TomlError
from pipelex.tools.misc.toml_utils import load_toml_from_bytes, load_toml_from_content
from pipelex.tools.typing.pydantic_utils import format_pydantic_validation_error


def _decode_error_position(exc: UnicodeDecodeError) -> tuple[int, int]:
    """The line and the column, both counted from 1 as tomli counts them, of the first byte that did not decode.

    The bytes before it decode, so the column counts the characters before it on its line.
    """
    before = exc.object[: exc.start].decode("utf-8")
    line_start = before.rfind("\n") + 1
    return before.count("\n") + 1, len(before) - line_start + 1


def undecodable_mthds_error(*, error: UnicodeDecodeError, source: str | None) -> MthdsParserError:
    """The refusal of an MTHDS file that is not UTF-8 text: ``method.syntax``, located at its first byte that does not decode.

    TOML is UTF-8 text, so such a file does not parse: it is the method's syntax fault, which every command reports as
    ``validate`` does, and never a file this machine cannot read.
    """
    line, column = _decode_error_position(error)
    msg = f"The MTHDS file is not UTF-8 text: the byte at line {line}, column {column} does not decode."
    return (
        MthdsParserError(
            msg,
            validation_errors=[PipelexBundleBlueprintValidationErrorData(source=source, message=msg, line=line, column=column)],
        )
        .with_error_code(CoreCode.METHOD_SYNTAX)
        .with_params(finding=msg)
    )


def decode_mthds_text(*, content: bytes, source: str | None) -> str:
    """The text of an MTHDS file read as bytes, decoded as the parser decodes a file it reads itself.

    Raises:
        MthdsParserError: The bytes are not UTF-8 text (:func:`undecodable_mthds_error`).
    """
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise undecodable_mthds_error(error=exc, source=source) from exc


class MthdsParser(BaseModel):
    """MTHDS -> PipelexBundleBlueprint"""

    @classmethod
    def make_pipelex_bundle_blueprint(
        cls,
        bundle_path: Path | None = None,
        *,
        bundle_data: bytes | None = None,
        mthds_content: str | None = None,
        mthds_source: str | None = None,
        file_origin: BundleFileOrigin = BundleFileOrigin.METHOD_TREE,
    ) -> PipelexBundleBlueprint:
        """Parse one MTHDS source into a ``PipelexBundleBlueprint``.

        Exactly one of ``bundle_path`` (load from disk) or ``mthds_content``
        (load from a string) must be provided. ``mthds_source`` is an optional
        logical source for the *in-memory* path: the API submits sourceless bundle
        text (``mthds_contents: list[str]``), so without it ``blueprint.source``
        is ``None`` and cross-file diagnostics misfire. It is seeded into the
        blueprint dict before validation (as the ``source`` field), so it lands
        both on the validated blueprint AND on any blueprint-validation error the
        categorizer reads off that dict — mirroring the real file path the disk
        path already records, and overriding any ``source`` the bundle text
        itself declared. With ``bundle_path``, it names the file in place of its path on
        this host, as a host names a file of a tree it wrote out for a caller by its tree path. ``bundle_data`` is the
        file's bytes when the caller read them already, such as a loader that read them against the hash its method
        tree's listing recorded: they are parsed in place of a read of ``bundle_path``, which still names the file.

        ``file_origin`` says where the bundle's steps find the files they name, and so the rule a file
        reference, such as a ``PipeDocGen`` step's ``template_file``, is held to when the blueprint validates.
        A caller loading ``mthds_content`` that no loader will place in a method tree passes ``SUBMITTED_FILES``:
        such a bundle reads only the files submitted with it, so a step naming a file none of them could be keyed
        by, such as one through a ``..`` segment, is refused here, as a blueprint item at the step, whatever the
        request sends. ``METHOD_TREE``, the default, checks a reference's form alone, for the load to resolve it
        in the bundle's tree; it is the only origin of a bundle read from ``bundle_path``, so it is ignored there.
        """
        blueprint_dict: dict[str, Any]
        validation_context: BundleValidationContext
        mthds_text: str
        try:
            if bundle_path is not None:
                file_data = bundle_data if bundle_data is not None else Path(bundle_path).read_bytes()
                blueprint_dict = load_toml_from_bytes(data=file_data, source=bundle_path)
                mthds_text = file_data.decode()
                blueprint_dict[PIPELEX_BUNDLE_BLUEPRINT_SOURCE_FIELD] = mthds_source if mthds_source is not None else str(bundle_path)
                validation_context = BundleValidationContext(file_origin=BundleFileOrigin.METHOD_TREE)
            elif mthds_content is not None:
                validation_context = BundleValidationContext(file_origin=file_origin)
                blueprint_dict = load_toml_from_content(content=mthds_content)
                mthds_text = mthds_content
                # Seed the logical source unconditionally (``None`` when unnamed): this
                # overrides any ``source`` the bundle text declared and keeps the success
                # path (``model_validate`` below) and the error path (the categorizer,
                # which reads ``source`` off this dict) in agreement on one value.
                blueprint_dict[PIPELEX_BUNDLE_BLUEPRINT_SOURCE_FIELD] = mthds_source
            else:
                msg = "Either 'bundle_path' or 'mthds_content' must be provided for the MthdsParser to make a PipelexBundleBlueprint"
                raise MthdsParserError(msg).with_error_code(CoreCode.RUNTIME_UNEXPECTED)
        except TomlError as exc:
            toml_message = exc.message
            if bundle_path is not None and mthds_source is not None:
                # The file is named by its source, never by its path on this host, the error's message included.
                toml_message = toml_message.replace(str(bundle_path), mthds_source)
            msg = f"TOML syntax error at line {exc.lineno}, column {exc.colno}: {toml_message}"
            source = str(bundle_path) if bundle_path is not None and mthds_source is None else mthds_source
            raise (
                MthdsParserError(
                    msg,
                    validation_errors=[
                        PipelexBundleBlueprintValidationErrorData(
                            source=source,
                            message=msg,
                            # tomli counts both from 1, as the item's locators do.
                            line=exc.lineno,
                            column=exc.colno,
                        )
                    ],
                )
                .with_error_code(CoreCode.METHOD_SYNTAX)
                .with_params(finding=msg)
            ) from exc
        except UnicodeDecodeError as exc:
            # tomli reads a file as bytes and decodes them as UTF-8, so a file of a tree that is not text fails here.
            source = mthds_source if mthds_source is not None else str(bundle_path)
            raise undecodable_mthds_error(error=exc, source=source) from exc

        if not blueprint_dict:
            msg = "Could not make 'PipelexBundleBlueprint': no blueprint found in the MTHDS file"
            raise MthdsParserError(msg).with_error_code(CoreCode.METHOD_SCHEMA_VIOLATION)

        try:
            # ``source`` is already populated from the seeded ``blueprint_dict`` above
            # (disk path → real file path; in-memory path → ``mthds_source``), so no
            # post-validate re-assignment is needed.
            pipelex_bundle_blueprint = PipelexBundleBlueprint.model_validate(blueprint_dict, context=validation_context)
        except ValidationError as exc:
            # TODO: Move this to the validate_bundle function
            # Every error becomes an item, categorized or not, so none hides another; only a concept's
            # union-branch noise is left out, its table branch reporting the same fault.
            blueprint_validation_errors: list[PipelexBundleBlueprintValidationErrorData] = []

            concept_resolver = make_raw_bundle_concept_resolver(blueprint_dict=blueprint_dict)
            for error in exc.errors():
                categorized_error = categorize_blueprint_validation_error(
                    blueprint_dict=blueprint_dict, error=error, concept_resolver=concept_resolver
                )
                if categorized_error:
                    blueprint_validation_errors.append(categorized_error)

            raise MthdsParserError(
                message=format_pydantic_validation_error(exc),
                validation_errors=blueprint_validation_errors,
            ) from exc

        try:
            elaborated_blueprint = BundleElaborator.elaborate(bundle=pipelex_bundle_blueprint)
        except BundleElaboratorError as exc:
            # The elaborator names the pipe it could not elaborate and what it found, which the verdict's item renders.
            raise MthdsParserError(message=str(exc)).with_error_code(CoreCode.METHOD_SCHEMA_VIOLATION).with_params(**exc.given_params) from exc
        # Only a bundle read from a file here may read beside it: a content string's `mthds_source` is a label.
        if bundle_path is not None:
            elaborated_blueprint.mark_read_from_host_file(bundle_file=Path(bundle_path))
        elaborated_blueprint.record_mthds_text(mthds_text=mthds_text)
        return elaborated_blueprint
