import datetime
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

import shortuuid
from mthds.protocol.pipeline_inputs import StuffContentOrData
from mthds.protocol.problem.registry import CoreCode
from pydantic import BaseModel, ValidationError, field_validator

from pipelex.core.concepts.concept import Concept
from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.concept_provider_abstract import ConceptProviderAbstract
from pipelex.core.concepts.exceptions import ConceptLibraryConceptNotFoundError, ConceptStructureClassNotFoundError, ConceptValueError
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.concepts.refused_search import refused_search_items_of
from pipelex.core.concepts.validation import validate_concept_ref
from pipelex.core.stuffs.exceptions import StuffFactoryError
from pipelex.core.stuffs.gap_content import GapContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.stuff import DictStuff, Stuff
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.stuff_content_factory import StuffContentFactory
from pipelex.core.stuffs.text_content import TextContent
from pipelex.errors.error_codes import error_code_spec
from pipelex.errors.unsupported_reasons import REMOTE_TABLE_UNSUPPORTED_REASON
from pipelex.language.contract_facts import PatternSearchBudget, charging_pattern_searches_to
from pipelex.runtime_hub import get_class_registry
from pipelex.tools.storage.storage_provider_abstract import PIPELEX_STORAGE_SCHEME
from pipelex.tools.tabular.csv_codec import is_tabular_path
from pipelex.tools.tabular.exceptions import CsvError
from pipelex.tools.tabular.table_reader import list_content_from_table_file
from pipelex.tools.typing.pydantic_utils import format_validation_error_without_input, iter_located_validation_errors
from pipelex.tools.uri.data_url_exceptions import DataUrlError
from pipelex.tools.uri.resolved_uri import ResolvedLocalPath, ResolvedUri
from pipelex.tools.uri.uri_read_scope import authorize_uri_read
from pipelex.tools.uri.uri_resolver import resolve_uri

# The schemes of the remote locations Pipelex itself reads, which a refusal of a table given at one names. Any other
# scheme is the caller's own text, as free as a url's host or path, since `urlsplit` takes whatever precedes the first
# colon when letters, digits, `+`, `-` and `.` make it up: such a refusal names none.
_NAMED_REMOTE_SCHEMES: frozenset[str] = frozenset({"http", "https", "s3", "gs", PIPELEX_STORAGE_SCHEME.removesuffix("://")})


# The kind of file a table input is read as, the `file_type` of `input.file_unreadable`.
_TABLE_FILE_TYPE = "csv"


def _input_request_field(*, name: str | None) -> str:
    """The request's field, as a dotted path, that gives a table input: `inputs.<name>`, or `inputs` for an unnamed one."""
    return f"inputs.{name}" if name is not None else "inputs"


class StuffBlueprint(BaseModel):
    stuff_name: str
    concept_ref: str
    content: dict[str, Any] | str

    @field_validator("concept_ref")
    @classmethod
    def validate_concept_ref_field(cls, concept_ref: str) -> str:
        validate_concept_ref(concept_ref)
        return concept_ref


class StuffFactory:
    @classmethod
    def make_stuff_code(cls) -> str:
        return shortuuid.uuid()[:5]

    @classmethod
    def make_stuff_name(cls, concept: Concept) -> str:
        return Stuff.make_stuff_name(concept=concept)

    @classmethod
    def make_from_str(cls, str_value: str, *, name: str) -> Stuff:
        return cls.make_stuff(
            concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.TEXT),
            content=TextContent(text=str_value),
            name=name,
        )

    @classmethod
    def make_from_concept_ref(cls, concept_ref: str, *, concept_provider: ConceptProviderAbstract, name: str, content: StuffContent) -> Stuff:
        validate_concept_ref(concept_ref)
        concept = concept_provider.get_required_concept(concept_ref=concept_ref)
        return cls.make_stuff(
            concept=concept,
            content=content,
            name=name,
        )

    @classmethod
    def make_stuff(
        cls,
        concept: Concept,
        *,
        content: StuffContent,
        name: str | None = None,
        code: str | None = None,
    ) -> Stuff:
        if not code:
            code = cls.make_stuff_code()

        if not name:
            name = cls.make_stuff_name(concept=concept)

        return Stuff(
            concept=concept,
            content=content,
            stuff_name=name,
            stuff_code=code,
        )

    @classmethod
    def make_from_blueprint(cls, blueprint: StuffBlueprint, *, concept_provider: ConceptProviderAbstract) -> "Stuff":
        if isinstance(blueprint.content, str) and concept_provider.is_compatible(
            tested_concept=concept_provider.get_required_concept(concept_ref=blueprint.concept_ref),
            wanted_concept=concept_provider.get_native_concept(native_concept=NativeConceptCode.TEXT),
        ):
            the_stuff = cls.make_stuff(
                concept=concept_provider.get_native_concept(native_concept=NativeConceptCode.TEXT),
                content=TextContent(text=blueprint.content),
                name=blueprint.stuff_name,
            )
        else:
            the_stuff_content = StuffContentFactory.make_stuff_content_from_concept_required(
                concept=concept_provider.get_required_concept(concept_ref=blueprint.concept_ref),
                value=blueprint.content,
            )
            the_stuff = cls.make_stuff(
                concept=concept_provider.get_required_concept(concept_ref=blueprint.concept_ref),
                content=the_stuff_content,
                name=blueprint.stuff_name,
            )
        return the_stuff

    @classmethod
    def _make_text_content(cls, *, concept: Concept, text: str) -> TextContent:
        """A string under a Text-compatible concept, held in the concept's own class when that class is a text one.

        So `{"concept": "Markdown", "content": "..."}` holds a `MarkdownContent`, which the views format, and a
        concept refining Text or Markdown keeps its generated class, as the YesNo and Date arms keep theirs. A
        concept that is Text-compatible through its shape alone, or whose class is not registered, gets a
        `TextContent`, as every Text-compatible concept did before.
        """
        the_class = get_class_registry().get_class(name=concept.structure_class_name)
        if isinstance(the_class, type) and issubclass(the_class, TextContent):
            return the_class(text=text)
        return TextContent(text=text)

    @classmethod
    def combine_stuffs(
        cls,
        stuff_contents: dict[str, StuffContent],
        *,
        concept: Concept,
        name: str | None = None,
        code: str | None = None,
    ) -> Stuff:
        """Combine a dictionary of stuffs into a single stuff, the pattern searches of its fields sharing one output's budget.

        Raises:
            StuffFactoryError: The concept's class refuses the combined contents, `pipe.output_invalid`.
            WorkRefusedError: The work policy refuses to search one of them for the `pattern` of its field.
        """
        the_subclass = get_class_registry().get_required_subclass(name=concept.structure_class_name, base_class=StuffContent)
        try:
            with charging_pattern_searches_to(budget=PatternSearchBudget.for_output(lets_work_refusals_out=True)):
                the_stuff_content = the_subclass.model_validate(obj=stuff_contents)
        except ValidationError as exc:
            # The branches' outputs are the run's data: the refusal names the fields and reasons, never the values.
            msg = (
                f"Error combining stuffs for concept {concept.code}, stuff named `{name}`: "
                f"{format_validation_error_without_input(validation_error=exc, validated_type=the_subclass)}"
            )
            raise StuffFactoryError(msg).with_error_code(CoreCode.PIPE_OUTPUT_INVALID) from exc
        return cls.make_stuff(
            concept=concept,
            content=the_stuff_content,
            name=name,
            code=code,
        )

    @classmethod
    def _make_content_refusal(
        cls, *, name: str | None, concept_ref: str, content_class: type[StuffContent], validation_error: ValidationError, what: str
    ) -> StuffFactoryError:
        """The refusal of an input's content that its concept's class does not validate, ``input.invalid``.

        The content is the run's data: the message names each refused field as far as the class's schema names it, and
        its reason, never the value, and the first refused field is the problem's ``field``. A field the work policy
        refused to search adds the policy's words as the problem's one item (``refused_search_items_of``).
        """
        reasons = format_validation_error_without_input(validation_error=validation_error, validated_type=content_class)
        msg = (
            f"Trying to create a Stuff '{name}' in the inputs of your pipe, from a dict that should represent a StuffContentOrData "
            f"but {what} does not fit the concept '{concept_ref}': {reasons}"
        )
        located_errors = iter_located_validation_errors(validation_error=validation_error, validated_type=content_class)
        refused_field = next((located_error.location for located_error in located_errors if located_error.location is not None), None)
        params: dict[str, str] = {}
        if name is not None:
            params["input"] = name
        if refused_field is not None:
            params["field"] = refused_field
        refused_search_items = refused_search_items_of(validation_error=validation_error, validated_type=content_class, input_name=name)
        return StuffFactoryError(msg).with_params(**params).with_items(items=refused_search_items)

    @classmethod
    def _try_make_csv_list_stuff(
        cls,
        concept: Concept,
        *,
        concept_provider: ConceptProviderAbstract,
        content: dict[str, Any],
        name: str | None,
        code: str | None,
        read_scope: str | None,
    ) -> Stuff | None:
        """Wrap :meth:`try_make_csv_list_content` into a ``Stuff`` (Case 2.5 envelope path)."""
        list_content = cls.try_make_csv_list_content(concept, concept_provider=concept_provider, content=content, name=name, read_scope=read_scope)
        if list_content is None:
            return None
        return cls.make_stuff(concept=concept, content=list_content, name=name, code=code)

    @classmethod
    def try_make_csv_list_content(
        cls,
        concept: Concept,
        *,
        concept_provider: ConceptProviderAbstract,
        content: dict[str, Any],
        name: str | None,
        read_scope: str | None,
    ) -> ListContent[StuffContent] | None:
        """Build a ``ListContent[row-concept]`` from a ``{"url": "...csv"}`` or ``{"url": "...xlsx"}`` input reference.

        A ``.xlsx`` workbook is read from its only Excel Table, through the reader a ``PipeStructure`` step reads one
        with, which needs the optional ``tabular`` extra (``pipelex.tools.tabular.table_reader``).

        Detection is gated to the explicit wrapper shape — ``content`` must be *exactly*
        ``{"url": <tabular path>}`` — under a non-native structured concept. Each data row then
        becomes one instance of the concept's structure class, so one CSV yields one
        ``ListContent`` (the concept names the *row* type). Returns ``None`` for an ordinary
        record dict — no ``url`` key, sibling keys alongside ``url``, a non-tabular suffix, a
        native concept, or a concept that is or refines a native file concept (``Image``,
        ``Document``: a workbook given to a ``template_input`` or to a spreadsheet-reading
        ``PipeStructure`` is the file itself) — so the caller falls through to normal dict handling. The single-key gate
        keeps a real record that merely *has* a ``url`` field (e.g. ``{"label": "Home", "url":
        "report.csv"}``) from being silently reduced to a table with its sibling keys dropped.

        Shared by the bottom-up factory (Case 2.5 envelope) and the top-down ``InputShaper``
        (a bare tabular path / bare ``{"url": ...}`` under a declared structured list, Smart Inputs
        D11). The shaper resolves a relative path against the inputs-file dir before calling in, so
        this method's own gates operate on an already-resolved url.

        v1 reads LOCAL paths only: a tabular-suffixed remote ``url`` (``http(s)``/``s3``/``gs``/
        ``pipelex-storage``) is rejected with a clear ``CsvError`` rather than opened as a local path.
        And a local path is read only when ``read_scope`` allows it: a run with a read scope reads
        nothing from the local disk (see :mod:`pipelex.tools.uri.uri_read_scope`), so there a table
        input is refused before it is opened.
        (A base64 data URL carries no file suffix, so it is never detected as tabular and simply
        falls through to ordinary record handling.)
        """
        url = content.get("url")
        if not isinstance(url, str):
            return None
        if set(content) != {"url"}:
            # Only the bare {"url": ...} wrapper is a table reference; a record with other keys
            # alongside `url` stays a record (its siblings must not be dropped).
            return None
        if Concept.is_native_concept(concept=concept):
            # Native file concepts (Image, PDF, ...) own their own url handling; never hijack them.
            # Checked BEFORE url parsing so a native concept never raises a CSV-flavored error.
            return None
        try:
            is_file_concept = concept_provider.is_file_concept(concept=concept)
        except ConceptStructureClassNotFoundError:
            # A concept whose class does not resolve can be compared by structure no more than it can be built: it is
            # taken for no file concept, and the table path below, or the record path, reports the missing class.
            is_file_concept = False
        if is_file_concept:
            # A concept refining a native file concept (a workbook given to a `template_input`, a spreadsheet a
            # `PipeStructure` reads) holds the file itself, whatever its suffix: never hijack it as a table of rows.
            # Checked BEFORE url parsing too, so such a file never raises a CSV-flavored error.
            return None
        # Parse the URL once, up front. A malformed url (e.g. a bad IPv6 bracket like ``https://[``)
        # makes ``urlsplit`` itself raise ``ValueError`` — convert that to a redacted CsvError rather
        # than let it escape into a traceback that would surface the raw (possibly token-bearing) url.
        try:
            url_parts = urlsplit(url)
        except ValueError as exc:
            msg = (
                f"CSV input supports local file paths only in v1, but stuff '{name}' for concept "
                f"'{concept.concept_ref}' has a url that could not be parsed. "
                "Download the file locally and reference it by path."
            )
            raise (
                CsvError(msg)
                .with_input(input_name=name)
                .with_error_code(CoreCode.INPUT_FILE_UNREADABLE)
                .with_params(file_type=_TABLE_FILE_TYPE, reason="the URL does not parse")
            ) from exc
        # Detect the tabular suffix on the URL's PATH component only. A raw URL fed to ``Path`` keeps
        # any ``?query``/``#fragment`` inside ``.suffix`` (e.g. an S3 presigned ``...csv?X-Amz-...``),
        # which would hide the ``.csv`` and let a remote ref slip past the local-only guard below.
        if not is_tabular_path(Path(url_parts.path)):
            return None

        try:
            row_model = concept_provider.get_structure_class(concept=concept)
        except ConceptValueError as exc:
            # Keep the codec's typed-error boundary intact: an unregistered structure class is no fault of the caller's
            # table but of the method's concept, which cannot be built, and never a raw ValueError escaping into the runner.
            msg = f"CSV input for stuff '{name}': concept '{concept.concept_ref}' has no registered structure class to read CSV rows into."
            raise (
                CsvError(msg)
                .with_input(input_name=name)
                .with_error_code(CoreCode.METHOD_CONCEPT_INVALID)
                .with_params(concept=concept.concept_ref, finding="it has no structure class to read rows into")
            ) from exc

        # Accept only genuine local paths. `file://` resolves to a scheme-free local path; an http(s)/
        # base64/pipelex-storage url is a non-local ResolvedUri; an `s3://`/`gs://`-style scheme slips
        # through as a ResolvedLocalPath but keeps `://` in its path, so reject those too. A `data:` URL
        # in a form the resolver does not read is no local path either, and is refused the same way.
        resolved: ResolvedUri | None
        try:
            resolved = resolve_uri(url)
        except DataUrlError:
            resolved = None
        if not isinstance(resolved, ResolvedLocalPath) or "://" in resolved.path:
            # The url is the input's value, which no message carries: it can be a signed link whose query holds a
            # credential, and its host and path are the caller's data. The input's name identifies it, and so does its
            # scheme when it is one Pipelex reads: any other scheme is the caller's own text too.
            in_scheme = f", in the scheme '{url_parts.scheme}'" if url_parts.scheme in _NAMED_REMOTE_SCHEMES else ""
            msg = (
                f"CSV input supports local file paths only in v1, but stuff '{name}' for concept "
                f"'{concept.concept_ref}' points at a remote or non-local url{in_scheme}. "
                "Download the file locally and reference it by path."
            )
            raise (
                CsvError(msg)
                .with_input(input_name=name)
                .with_error_code(CoreCode.REQUEST_UNSUPPORTED)
                .with_params(field=_input_request_field(name=name), reason=REMOTE_TABLE_UNSUPPORTED_REASON)
            )

        authorize_uri_read(
            uri=url,
            read_scope=read_scope,
            position=f"the table given for input '{name}'" if name is not None else "a table given as an input",
            input_name=name,
        )
        try:
            return list_content_from_table_file(path=Path(resolved.path), row_model=row_model, input_name=name)
        except CsvError as exc:
            # The codec names the file by the input it was given as, and the problem names and locates it as well: the input,
            # and, for a code naming the field at fault, the input itself when the codec located the fault nowhere inside it.
            exc.with_input(input_name=name)
            if name is not None and "field" in error_code_spec(exc.resolve_error_code()).param_names and exc.given_params.get("field") is None:
                exc.with_params(field=name)
            raise

    @classmethod
    def _resolve_entry_concept(
        cls,
        *,
        concept_provider: ConceptProviderAbstract,
        concept_ref_or_code: str,
        search_scope: str | None,
        context_msg: str,
    ) -> Concept:
        """Resolve a human-supplied concept string, wrapping any refusal with the caller's context.

        The one place the entry-concept boundary is caught: every input shape funnels through
        here, so a change to what the lookup raises or how the failure reads is a single edit.
        """
        try:
            return concept_provider.get_required_entry_concept(concept_ref_or_code=concept_ref_or_code, search_scope=search_scope)
        except ConceptLibraryConceptNotFoundError as exc:
            msg = f"{context_msg} the concept of name '{concept_ref_or_code}' could not be resolved: {exc}"
            raise StuffFactoryError(msg).with_error_code(CoreCode.INPUT_WRONG_CONCEPT) from exc

    @classmethod
    def make_stuff_from_stuff_content_or_data(
        cls,
        stuff_content_or_data: StuffContentOrData,
        *,
        concept_provider: ConceptProviderAbstract,
        name: str | None = None,
        code: str | None = None,
        search_scope: str | None = None,
        read_scope: str | None,
    ) -> Stuff:
        """Create a Stuff from StuffContentOrData covering all pipeline inputs cases.

        ``read_scope`` is the run's read scope, which a table read from a ``{"url": "...csv"}``
        content (Case 2.5) must satisfy; ``None`` for an unscoped run.

        Case 1: Direct content (no 'concept' key)
            1.1: str → TextContent with Text concept
            1.2: list[str] → ListContent[TextContent] with Text concept
            1.3: StructuredContent → Use the StructuredContent, infer concept from class name
            1.4: list[StuffContent] → ListContent[StuffContent], infer concept from first item
            1.5: ListContent[StuffContent] → Use the ListContent, infer concept from first item

        Note: StructuredContent (1.3) and ListContent (1.5) are separate cases at the same level.
              Both inherit from StuffContent but handle different content types.

        Case 2: Dict with 'concept' AND 'content' keys (can be plain dict or DictStuff instance)
            2.1/2.1b: {"concept": "Text"/"native.Text", "content": str} → TextContent with Text concept
            2.1c: {"concept": "Markdown"/"domain.Concept", "content": str} → that concept's text class, e.g. MarkdownContent
                  (if Text-compatible; TextContent when the class is not a TextContent subclass)
            2.1d: {"concept": "YesNo"/"domain.Concept", "content": bool} → YesNoContent (if YesNo-compatible)
            2.1e: {"concept": "Date"/"domain.Concept", "content": date/datetime obj} → DateContent (if Date-compatible)
            2.1f: {"concept": "Date"/"domain.Concept", "content": ISO str} → DateContent (if Date-compatible, checked after Text)
            2.1g: {"concept": "Time"/"domain.Concept", "content": time obj or ISO str} → TimeContent (if Time-compatible)
            2.2/2.2b: {"concept": "...", "content": list[str]} → ListContent of the concept's text class, as in 2.1c
            2.3: {"concept": "...", "content": StuffContent} → Use the StuffContent
            2.4: {"concept": "...", "content": list[StuffContent]} → ListContent[StuffContent]
            2.5: {"concept": "...", "content": dict} → Create StuffContent from dict
            2.6: {"concept": "...", "content": list[dict]} → ListContent[StuffContent] from dicts
        """
        # ==================== CASE 1: Direct content (no concept key) ====================
        if not isinstance(stuff_content_or_data, dict):
            # Case 1.1: str → TextContent with Text concept
            if isinstance(stuff_content_or_data, str):
                return cls.make_stuff(
                    concept=concept_provider.get_native_concept(native_concept=NativeConceptCode.TEXT),
                    content=TextContent(text=stuff_content_or_data),
                    name=name,
                    code=code,
                )

            # Case 1.5: ListContent[StuffContent] → Use the ListContent, infer concept from first item
            # Must check BEFORE Case 1.3 because ListContent is also a StuffContent
            if isinstance(stuff_content_or_data, ListContent):
                list_content = cast("ListContent[StuffContent]", stuff_content_or_data)

                # The items that exist say what the list is of: a gap holds no concept.
                values = list_content.values
                if len(values) == 0:
                    list_label = "a ListContent whose every item is missing" if list_content.has_gaps else "empty ListContent"
                    msg = f"Cannot create Stuff '{name}' from {list_label}"
                    raise StuffFactoryError(msg)

                first_item = values[0]

                # Check that items are StuffContent
                if not isinstance(first_item, StuffContent):  # pyright: ignore[reportUnnecessaryIsInstance]
                    msg = (
                        f"Trying to create a Stuff '{name}' from a ListContent but "
                        f"the items are not StuffContent. First item is of type {type(first_item).__name__}. "
                        "ListContent items must be subclasses of StuffContent."
                    )
                    raise StuffFactoryError(msg)

                # Check all items are of the same type
                for item_index, item in enumerate(list_content.items):
                    if not isinstance(item, (type(first_item), GapContent)):
                        # The item is the run's data: the message names its position and its type, never its value.
                        msg = (
                            f"Trying to create a Stuff '{name}' from a ListContent of '{type(first_item).__name__}' "
                            f"but the items are not of the same type: the item at index {item_index} is of type {type(item).__name__}. "
                            "Every items of the list should be an identical type."
                        )
                        raise StuffFactoryError(msg)

                # Get concept from first item's class name
                content_class_name = type(first_item).__name__

                # Check if it's a native concept
                if "Content" in content_class_name and NativeConceptCode.is_native_concept_ref_or_code(
                    concept_ref_or_code=content_class_name.split("Content")[0]
                ):
                    concept = concept_provider.get_native_concept(native_concept=NativeConceptCode(content_class_name.split("Content")[0]))
                else:
                    concept = cls._resolve_entry_concept(
                        concept_provider=concept_provider,
                        concept_ref_or_code=content_class_name,
                        search_scope=search_scope,
                        context_msg=f"Trying to create a Stuff '{name}' from a ListContent but",
                    )

                return cls.make_stuff(
                    concept=concept,
                    content=list_content,
                    name=name,
                    code=code,
                )

            # Case 1.3: StuffContent object (includes both native and StructuredContent) → Infer concept from class name
            if isinstance(stuff_content_or_data, StuffContent):
                stuff_content = stuff_content_or_data
                content_class_name = stuff_content_or_data.__class__.__name__

                # Check if it's a native concept
                if "Content" in content_class_name and NativeConceptCode.is_native_concept_ref_or_code(
                    concept_ref_or_code=content_class_name.split("Content")[0]
                ):
                    # It's a native concept like TextContent, ImageContent, etc.
                    concept = concept_provider.get_native_concept(native_concept=NativeConceptCode(content_class_name.split("Content")[0]))
                else:
                    # It's a StructuredContent, try to find the concept
                    concept = cls._resolve_entry_concept(
                        concept_provider=concept_provider,
                        concept_ref_or_code=content_class_name,
                        search_scope=search_scope,
                        context_msg=f"Trying to create a Stuff '{name}' from a StuffContent '{content_class_name}' but",
                    )

                return cls.make_stuff(
                    concept=concept,
                    content=stuff_content,
                    name=name,
                    code=code,
                )

            # Case 1.2 or 1.4: list → ListContent
            if isinstance(stuff_content_or_data, list):
                if len(stuff_content_or_data) == 0:
                    msg = f"Cannot create Stuff '{name}' from empty list"
                    raise StuffFactoryError(msg)

                first_item = stuff_content_or_data[0]

                # Case 1.2: list[str] → ListContent[TextContent] with Text concept
                if isinstance(first_item, str):
                    for item_index, item in enumerate(stuff_content_or_data):
                        if not isinstance(item, str):
                            msg = (
                                f"Trying to create a Stuff '{name}' from a list of strings but the item at index {item_index}, "
                                f"of type {type(item).__name__}, is not a string. "
                                "Every items of the list should be a identical type. If its a string, everything should be a string."
                            )
                            raise StuffFactoryError(msg)

                    items = [TextContent(text=item) for item in cast("list[str]", stuff_content_or_data)]
                    return cls.make_stuff(
                        concept=concept_provider.get_native_concept(native_concept=NativeConceptCode.TEXT),
                        content=ListContent(items=items),
                        name=name,
                        code=code,
                    )

                # Case 1.4: list[StuffContent] → ListContent[StuffContent]
                elif isinstance(first_item, StuffContent):  # pyright: ignore[reportUnnecessaryIsInstance]
                    # Get the concept from the first item's class name
                    content_class_name = type(first_item).__name__

                    # Check all items are of the same type
                    for item_index, item in enumerate(stuff_content_or_data):
                        if not isinstance(item, type(first_item)):
                            msg = (
                                f"Trying to create a Stuff '{name}' from a list of '{type(first_item).__name__}' "
                                f"but the items are not of the same type: the item at index {item_index} is of type {type(item).__name__}. "
                                "Every items of the list should be a identical type. If its a string, everything should be a string."
                            )
                            raise StuffFactoryError(msg)

                    # Check if it's a native concept
                    if "Content" in content_class_name and NativeConceptCode.is_native_concept_ref_or_code(
                        concept_ref_or_code=content_class_name.split("Content")[0]
                    ):
                        concept = concept_provider.get_native_concept(native_concept=NativeConceptCode(content_class_name.split("Content")[0]))
                    else:
                        concept = cls._resolve_entry_concept(
                            concept_provider=concept_provider,
                            concept_ref_or_code=content_class_name,
                            search_scope=search_scope,
                            context_msg=f"Trying to create a Stuff '{name}' from a list of StuffContent but",
                        )

                    return cls.make_stuff(
                        concept=concept,
                        content=ListContent(items=cast("list[StuffContent]", stuff_content_or_data)),
                        name=name,
                        code=code,
                    )
                else:
                    msg = f"Cannot create Stuff from list of {type(first_item)}. Type should be {StuffContentOrData}."
                    raise StuffFactoryError(msg)

        # ==================== CASE 2: Dict with 'concept' AND 'content' keys ====================
        # Convert DictStuff instance to plain dict if needed
        if isinstance(stuff_content_or_data, DictStuff):
            stuff_content_or_data = stuff_content_or_data.model_dump()

        if not isinstance(stuff_content_or_data, dict):
            msg = f"Unexpected type for stuff_content_or_data: {type(stuff_content_or_data)}.Type should be {StuffContentOrData}."
            raise StuffFactoryError(msg)

        # Check if it's a dict with concept and content keys
        if "concept" not in stuff_content_or_data:
            msg = f"Trying to create a Stuff '{name}' from a dict that should represent a StuffContentOrData but does not have a 'concept' key."
            raise StuffFactoryError(msg)

        if "content" not in stuff_content_or_data:
            msg = f"Trying to create a Stuff '{name}' from a dict that should represent a StuffContentOrData but does not have a 'content' key."
            raise StuffFactoryError(msg)

        # All Case 2 variants - dict with concept and content
        if len(stuff_content_or_data) != 2:
            msg = (
                f"Trying to create a Stuff '{name}' from a dict that should represent a StuffContentOrData but does not have "
                "exactly keys 'concept' and 'content'."
            )
            raise StuffFactoryError(msg)

        concept_ref = stuff_content_or_data["concept"]
        content = stuff_content_or_data["content"]

        # Get the concept from the library
        concept = cls._resolve_entry_concept(
            concept_provider=concept_provider,
            concept_ref_or_code=concept_ref,
            search_scope=search_scope,
            context_msg=f"Trying to create a Stuff '{name}' in the inputs of your pipe, from a dict that should represent a StuffContentOrData but",
        )

        # Case 2.1d: content is a bool → YesNoContent for a YesNo-compatible concept.
        # Checked BEFORE the str/int-ish arms (bool is a subclass of int) so a boolean never falls through to
        # the final "unexpected type" error. No string coercion: "yes"/"no" strings take the str path and fail there.
        if isinstance(content, bool):
            yes_no_concept = concept_provider.get_native_concept(native_concept=NativeConceptCode.YES_NO)
            if concept_provider.is_compatible(tested_concept=concept, wanted_concept=yes_no_concept, strict=True):
                return cls.make_stuff(
                    concept=concept,
                    content=StuffContentFactory.make_stuff_content_from_concept_required(concept=concept, value=content),
                    name=name,
                    code=code,
                )
            msg = (
                f"Trying to create a Stuff '{name}' in the inputs of your pipe, from a dict that should represent a StuffContentOrData "
                f"but the concept of name '{concept_ref}' is not compatible with native concept 'native.YesNo' (the content is a boolean)"
            )
            raise StuffFactoryError(msg).with_error_code(CoreCode.INPUT_WRONG_CONCEPT)

        # Case 2.1: content is a string
        if isinstance(content, str):
            # Check if concept is strictly compatible with Text (refinement = strict compatibility)
            text_concept = concept_provider.get_native_concept(native_concept=NativeConceptCode.TEXT)
            if concept_provider.is_compatible(tested_concept=concept, wanted_concept=text_concept, strict=True):
                return cls.make_stuff(
                    concept=concept,
                    content=cls._make_text_content(concept=concept, text=content),
                    name=name,
                    code=code,
                )
            # Case 2.1f: a strict-ISO date/datetime string under a Date-compatible concept builds a DateContent
            # (routed through the concept resolver so a refining subclass is honored, like the YesNo arm).
            date_concept = concept_provider.get_native_concept(native_concept=NativeConceptCode.DATE)
            if concept_provider.is_compatible(tested_concept=concept, wanted_concept=date_concept, strict=True):
                return cls.make_stuff(
                    concept=concept,
                    content=StuffContentFactory.make_stuff_content_from_concept_required(concept=concept, value=content),
                    name=name,
                    code=code,
                )
            # Case 2.1g: a strict-ISO time string under a Time-compatible concept builds a TimeContent.
            time_concept = concept_provider.get_native_concept(native_concept=NativeConceptCode.TIME)
            if concept_provider.is_compatible(tested_concept=concept, wanted_concept=time_concept, strict=True):
                return cls.make_stuff(
                    concept=concept,
                    content=StuffContentFactory.make_stuff_content_from_concept_required(concept=concept, value=content),
                    name=name,
                    code=code,
                )
            msg = (
                f"Trying to create a Stuff '{name}' in the inputs of your pipe, from a dict that should represent a StuffContentOrData "
                f"but the concept of name '{concept_ref}' is not compatible with native concept 'native.Text', 'native.Date', or 'native.Time'"
            )
            raise StuffFactoryError(msg).with_error_code(CoreCode.INPUT_WRONG_CONCEPT)

        # Case 2.1e: content is a bare date/datetime object (a TOML temporal literal used as envelope content)
        # → DateContent for a Date-compatible concept. isinstance(date) covers datetime (its subclass).
        if isinstance(content, datetime.date):
            date_concept = concept_provider.get_native_concept(native_concept=NativeConceptCode.DATE)
            if concept_provider.is_compatible(tested_concept=concept, wanted_concept=date_concept, strict=True):
                return cls.make_stuff(
                    concept=concept,
                    content=StuffContentFactory.make_stuff_content_from_concept_required(concept=concept, value=content),
                    name=name,
                    code=code,
                )
            msg = (
                f"Trying to create a Stuff '{name}' in the inputs of your pipe, from a dict that should represent a StuffContentOrData "
                f"but the concept of name '{concept_ref}' is not compatible with native concept 'native.Date' (the content is a date/datetime)"
            )
            raise StuffFactoryError(msg).with_error_code(CoreCode.INPUT_WRONG_CONCEPT)

        # Case 2.1g: content is a bare time object (a TOML time literal used as envelope content).
        if isinstance(content, datetime.time):
            time_concept = concept_provider.get_native_concept(native_concept=NativeConceptCode.TIME)
            if concept_provider.is_compatible(tested_concept=concept, wanted_concept=time_concept, strict=True):
                return cls.make_stuff(
                    concept=concept,
                    content=StuffContentFactory.make_stuff_content_from_concept_required(concept=concept, value=content),
                    name=name,
                    code=code,
                )
            msg = (
                f"Trying to create a Stuff '{name}' in the inputs of your pipe, from a dict that should represent a StuffContentOrData "
                f"but the concept of name '{concept_ref}' is not compatible with native concept 'native.Time' (the content is a time)"
            )
            raise StuffFactoryError(msg).with_error_code(CoreCode.INPUT_WRONG_CONCEPT)

        # Case 2.3: content is a StuffContent object (includes both native and StructuredContent)
        if isinstance(content, StuffContent):
            if concept.structure_class_name != content.__class__.__name__:
                msg = (
                    f"Trying to create a Stuff '{name}' in the inputs of your pipe, from a dict that should represent a StuffContentOrData "
                    f"but the concept of name '{concept_ref}' is not compatible with the content of type {content.__class__.__name__}"
                )
                raise StuffFactoryError(msg).with_error_code(CoreCode.INPUT_WRONG_CONCEPT)

            return cls.make_stuff(
                concept=concept,
                content=content,
                name=name,
                code=code,
            )

        # Case 2.5: content is a dict
        if isinstance(content, dict):
            content_dict = cast("dict[str, Any]", content)
            # CSV input: a {"url": "...csv"} under a structured row concept loads as ListContent[row-concept].
            csv_stuff = cls._try_make_csv_list_stuff(
                concept=concept, concept_provider=concept_provider, content=content_dict, name=name, code=code, read_scope=read_scope
            )
            if csv_stuff is not None:
                return csv_stuff

            the_class = get_class_registry().get_class(name=concept.structure_class_name)
            if the_class is None:
                msg = (
                    f"Trying to create a Stuff '{name}' in the inputs of your pipe, from a dict that should represent a StuffContentOrData "
                    f"but the concept of name '{concept_ref}' is not compatible with a dict content"
                )
                raise StuffFactoryError(msg).with_error_code(CoreCode.INPUT_WRONG_CONCEPT)

            try:
                dict_content = the_class.model_validate(obj=content)
            except ValidationError as exc:
                raise cls._make_content_refusal(
                    name=name, concept_ref=concept.concept_ref, content_class=the_class, validation_error=exc, what="its content"
                ) from exc
            return cls.make_stuff(
                name=name,
                code=code,
                concept=concept,
                content=dict_content,
            )

        # Case 2.2/2.2b/2.4/2.5/2.6: content is a list
        if isinstance(content, list):
            list_content_2 = cast("list[Any]", content)
            if len(list_content_2) == 0:
                # Case 2.7: the empty list is a VALUE, not a failure. Every arm below infers the
                # item type from `first_item`, which an empty list has none of — but here it does
                # not have to: the envelope NAMES the concept, so the items' type is already
                # known. This is the same verdict the top-down shaper reaches for a bare `[]`
                # under a plural slot (D2, "an empty list is legal and yields an empty
                # ListContent"); refusing it here made the two spellings of one input disagree.
                # Case 1.5 keeps raising, and must: with no concept key there is nothing to infer
                # an empty list's type from.
                return cls.make_stuff(
                    concept=concept,
                    content=ListContent[StuffContent](items=[]),
                    name=name,
                    code=code,
                )

            first_item = list_content_2[0]

            # Case 2.2/2.2b: list[str]
            if isinstance(first_item, str):
                for item_index, item in enumerate(list_content_2):
                    if not isinstance(item, str):
                        msg = (
                            f"Trying to create a Stuff '{name}' in the inputs of your pipe, from a list of strings but the item at index "
                            f"{item_index}, of type {type(item).__name__}, is not a string. "
                            "Every items of the list should be a identical type. If its a string, everything should be a string."
                        )
                        raise StuffFactoryError(msg)

                text_concept = concept_provider.get_native_concept(native_concept=NativeConceptCode.TEXT)
                if concept_provider.is_compatible(tested_concept=concept, wanted_concept=text_concept, strict=True):
                    items = [cls._make_text_content(concept=concept, text=item) for item in list_content_2]
                    return cls.make_stuff(
                        concept=concept,
                        content=ListContent(items=items),
                        name=name,
                        code=code,
                    )

                msg = f"Concept '{concept_ref}' is not compatible with list of text content"
                raise StuffFactoryError(msg).with_error_code(CoreCode.INPUT_WRONG_CONCEPT)

            # Case 2.4: list[StuffContent] (includes both native and StructuredContent)
            if isinstance(first_item, StuffContent):
                for item in list_content_2:
                    if not isinstance(item, type(first_item)):
                        msg = (
                            f"Trying to create a Stuff '{name}' in the inputs of your pipe, from a list of StuffContent "
                            "but the items are not of the same type. Every items of the list should be a identical type. "
                            f"If its a '{type(first_item).__name__}', everything should be a '{type(first_item).__name__}'."
                        )
                        raise StuffFactoryError(msg)

                return cls.make_stuff(
                    concept=concept,
                    content=ListContent(items=cast("list[StuffContent]", list_content_2)),
                    name=name,
                    code=code,
                )

            # Case 2.6: list[dict]
            if isinstance(first_item, dict):
                for item_index, item_dict in enumerate(list_content_2):
                    if not isinstance(item_dict, dict):
                        msg = (
                            f"Trying to create a Stuff '{name}' in the inputs of your pipe, from a list of dicts but "
                            f"the item at index {item_index}, of type {type(item_dict).__name__}, is not a dict. "
                            "Every items of the list should be a identical type. If its a dict, everything should be a dict."
                        )
                        raise StuffFactoryError(msg)

                # Create StuffContent objects from dicts, with the class the factory validates each one into
                item_class = get_class_registry().get_class(name=concept.structure_class_name) or TextContent
                stuff_items: list[StuffContent] = []
                for item_index, item_dict in enumerate(list_content_2):
                    try:
                        stuff_content = StuffContentFactory.make_stuff_content_from_concept_with_fallback(
                            concept=concept,
                            value=item_dict,
                        )
                    except ValidationError as exc:
                        raise cls._make_content_refusal(
                            name=name,
                            concept_ref=concept.concept_ref,
                            content_class=item_class,
                            validation_error=exc,
                            what=f"the item at index {item_index} of its content",
                        ) from exc
                    stuff_items.append(stuff_content)

                return cls.make_stuff(
                    concept=concept,
                    content=ListContent(items=stuff_items),
                    name=name,
                    code=code,
                )

            msg = f"Cannot create Stuff from list of {type(first_item)} in content"
            raise StuffFactoryError(msg)

        msg = f"Unexpected type for content value: {type(content)}"
        raise StuffFactoryError(msg)
