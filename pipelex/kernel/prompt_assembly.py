"""The user-prompt assembly every prompt-shaped operator shares: PipeLLM, PipeImgGen and PipeJudge.

A prompt template reads images and documents out of working memory through the references its
operator's factory resolved when the method loaded. Assembling the prompt means fetching each file a
reference names, numbering it, putting its numbered token where the template reads it, rendering the
template, and handing the model the files in the order their tokens number them. Three operators do
exactly this, so it is done here once: a second copy of the numbering would be free to drift from the
first, and a token that names a different file than the one handed over in its position mislabels the
prompt with nothing downstream able to notice.

**The registry is the single source of truth for the order.** Image tokens are numbered from
`ImageRegistry` indices and the image list is read back from the same registry, which also
deduplicates by URL. Documents are numbered in the order their references are registered.

**Several templates of one prompt share one `PromptFiles`**, so their tokens number one sequence: a
PipeLLM's system and user prompts, a PipeImgGen's positive and negative prompts. The ordering is
load-bearing. Every template's references are registered before any template renders, in the order
the caller lists them, and the templates render in that same order, so the nested images a
`with_images` filter registers while rendering come after every direct one.

**References come in three shapes.** A direct reference names one file (`photo`), a list reference names a list
of them (`album`, whose token is every item's token joined), and a dotted reference reaches a file through a
structure (`page.page_view`). A direct image or document is substituted as a template parameter; a dotted image
cannot be, since it lives inside an immutable artefact, so the registry's `finalize` hook turns it into its
token as Jinja2 prints it. A document reached by a dotted path (`claim.form`, or the list `claim.annexes`) is
printed as its token the same way, through the render's `DocumentTokens`, and so is a list of images reached by
one (`page.text_and_images.images`). A list that is an input itself stays in the context too, since a template
may loop over its files, as a `FileListArtefact`, whose text is the list's token. A field that holds no image or
document in this run, being optional in its structure or typed by a union whose other member it holds, is no
file: it takes no number, and the template prints it as it prints any other value.

**A file read from an item of a list is numbered when it is printed.** A template may read a file through a loop variable
(`{% for claim in claims %}{{ claim.form }}`), and a loop may skip items, so which files are sent is known only once it has
run. Its reference names a path crossing the list, `claims[].form`. Registering finds the documents at that path, since an
operator may have to convert them, and gives them no number. Rendering finds the files again in its own memory, by the same
path, and numbers each the first time a template prints it, after every direct file. One never printed is never sent, and
what is wrong with it, an address it lacks or a conversion that failed, fails the render only if a template prints it.

**A file no reference names is refused, never printed.** An input declared `Dynamic` may hold an image or a document in a
run, and nothing declared it, so no reference was made for it. A template printing it would write its URL as text, so the
render refuses it (`pipelex.kernel.undeclared_prompt_files`), naming the input and what to declare it as.

**An LLM prompt registers in its operator and renders in its leaf.** Registering reads only URLs out of
working memory, while rendering reads the texts, which may live in storage; on a host runtime the
operator is workflow code, which reads no storage. So an LLM operator registers, snapshots the
registry (`to_registrations`), and hands the snapshot to its leaf, which rebuilds the same registry
(`make_from_registrations`) and renders: the numbering is decided once, in the operator, and the
nested images a `with_images` filter registers while rendering still come after every direct one.
"""

from collections import ChainMap
from collections.abc import Mapping, Sequence
from typing import Any, Self, TypeVar, cast

from mthds.protocol.problem.registry import CoreCode
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from pipelex.cogt.document.prompt_document import PromptDocument
from pipelex.cogt.document.prompt_document_factory import PromptDocumentFactory
from pipelex.cogt.image.prompt_image import PromptImage
from pipelex.cogt.image.prompt_image_factory import PromptImageFactory
from pipelex.cogt.templating.prompt_file_registrations import ItemFiles, PromptFileRegistrations
from pipelex.cogt.templating.template_blueprint import TemplateBlueprint
from pipelex.cogt.templating.template_rendering import render_template
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.gap_content import GapContent
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.stuff_artefact import StuffArtefact
from pipelex.errors.problem import PipelexProblem, ProblemView, make_location, make_problem
from pipelex.kernel.exceptions import PromptContentError, UnsendablePromptDocumentError
from pipelex.kernel.file_list_artefact import FileListArtefact
from pipelex.kernel.prompt_references import DocumentReference, DocumentReferenceKind, ImageReference, ImageReferenceKind
from pipelex.kernel.undeclared_prompt_files import PresentedFiles, UndeclaredFileGuard
from pipelex.system.work_policy import WorkMeasure, WorkPlace, check_work, is_work_policy_askable
from pipelex.tools.jinja2.document_tokens import DocumentTokens
from pipelex.tools.jinja2.image_registry import ImageRegistry
from pipelex.tools.jinja2.item_paths import LIST_ITEM_SEGMENT, split_path_segments
from pipelex.tools.jinja2.jinja2_models import Jinja2ContextKey
from pipelex.tools.jinja2.template_owner import TemplateOwner
from pipelex.tools.misc.context_provider_abstract import ContextProviderAbstract
from pipelex.tools.misc.dict_utils import substitute_nested_in_context
from pipelex.tools.misc.exceptions import ContextProviderError
from pipelex.tools.misc.filetype_utils import UNKNOWN_FILE_TYPE
from pipelex.tools.misc.string_utils import find_private_path_segment
from pipelex.tools.templating.templating_style import TemplatingStyle

_ItemT = TypeVar("_ItemT")

# Why a document with no address cannot be sent, the `reason` of `input.file_unreadable`.
_NO_ADDRESS_REASON = "no_address"
_ADDRESS_TOO_LONG_REASON = "address_too_long"


class UserPromptContent(BaseModel):
    """One prompt template and the image and document references its operator's factory resolved for it."""

    template: TemplateBlueprint
    image_references: list[ImageReference] | None = None
    document_references: list[DocumentReference] | None = None
    dynamic_input_names: list[str] = Field(
        default_factory=list,
        description="The step's inputs declared `Dynamic`, whose images and documents no template of the step may print.",
    )


class AssembledUserPrompt(BaseModel):
    """A rendered prompt and the files it presents, each list in the order its tokens number it."""

    model_config = ConfigDict(frozen=True)

    text: str
    images: list[PromptImage]
    documents: list[PromptDocument]


async def assemble_user_prompt(
    *,
    prompt_content: UserPromptContent,
    context_provider: ContextProviderAbstract,
    templating_style: TemplatingStyle,
    extra_params: dict[str, Any] | None = None,
) -> AssembledUserPrompt:
    """Resolve one template's references, number them, render it, and collect its files in token order.

    Raises:
        PromptContentError: when a reference names something the context does not hold, or holds as
            the wrong type.
        UndeclaredPromptFileError: when the template prints a file an input declared `Dynamic` holds.
    """
    prompt_files = PromptFiles.make_from_references(
        context_provider=context_provider,
        image_references=prompt_content.image_references or [],
        document_references=prompt_content.document_references or [],
        dynamic_input_names=prompt_content.dynamic_input_names,
    )
    text = await prompt_files.render(
        template_blueprint=prompt_content.template,
        context_provider=context_provider,
        extra_params=prompt_files.template_params(extra_params=extra_params),
        templating_style=templating_style,
    )
    return AssembledUserPrompt(text=text, images=prompt_files.prompt_images(), documents=prompt_files.prompt_documents())


class PromptFiles:
    """The images and documents one prompt's templates reference, numbered once for all of them.

    Built from every template's references at once, then asked for the parameters the templates
    substitute and used to render each template in turn. Read the files back only after the last
    template rendered, since rendering registers the images a `with_images` filter reaches.
    """

    def __init__(self, *, dynamic_input_names: Sequence[str] = (), presented_files: PresentedFiles = PresentedFiles.IMAGES_AND_DOCUMENTS) -> None:
        # The inputs whose files no reference names, since `Dynamic` declares none: a template printing one is refused.
        self._dynamic_input_names = list(dynamic_input_names)
        self._presented_files = presented_files
        self._image_registry = ImageRegistry()
        # Each directly referenced image's 0-based registry index, keyed by its variable path, a list's
        # items keyed `album[1]`, `album[2]`, so the placeholders are numbered from the registry.
        self._image_registry_indices: dict[str, int] = {}
        self._list_image_paths: list[str] = []
        # Each referenced document keyed by its variable path, a list's items keyed `annexes[1]`, in the
        # order their references were registered, which is the order their tokens number them.
        self._documents: dict[str, PromptDocument] = {}
        self._list_document_paths: list[str] = []
        # The paths of the files read from the items of a list, numbered as they are printed, and the documents found there,
        # keyed by their place, `claims[2].form`.
        self._item_images: list[ItemFiles] = []
        self._item_documents: list[ItemFiles] = []
        self._unnumbered_documents: dict[str, PromptDocument] = {}
        # Why each document found there that cannot be sent cannot, raised if a template prints it.
        self._unsendable_documents: dict[str, PipelexProblem] = {}
        # Why each missing item of a referenced list is missing, keyed by its place as the items are, `album[2]`.
        self._missing_item_reasons: dict[str, str] = {}
        # What the prompt references, counted for the work policy: its files, and how many distinct images they registered.
        self._referenced_file_count = 0
        self._referenced_image_count = 0

    @classmethod
    def make_from_references(
        cls,
        *,
        context_provider: ContextProviderAbstract,
        image_references: Sequence[ImageReference],
        document_references: Sequence[DocumentReference],
        dynamic_input_names: Sequence[str] = (),
        presented_files: PresentedFiles = PresentedFiles.IMAGES_AND_DOCUMENTS,
    ) -> Self:
        """Fetch every referenced file out of the context and register it, in the order given.

        A reference whose root input is declared optional and absent is skipped before registration: it
        takes no number and hands over no file, and the template's guard (`@?photo`, `{% if photo %}`)
        renders it out. An absent required input is refused here.

        Raises:
            PromptContentError: when a reference names something the context does not hold, unless its
                root input is optional and absent, or holds it as the wrong type.
            WorkRefusedError: the work policy refuses the files the prompt references, asked before they are numbered.
        """
        prompt_files = cls(dynamic_input_names=dynamic_input_names, presented_files=presented_files)
        for image_reference in image_references:
            if _is_absent_optional(root_name=image_reference.root_name, is_optional=image_reference.is_optional, context_provider=context_provider):
                continue
            if image_reference.is_read_from_items:
                item_images = ItemFiles(path=image_reference.variable_path, is_list=image_reference.kind == ImageReferenceKind.DIRECT_LIST)
                if item_images not in prompt_files._item_images:
                    prompt_files._item_images.append(item_images)
                continue
            match image_reference.kind:
                case ImageReferenceKind.DIRECT:
                    prompt_files._register_direct_image(image_reference=image_reference, context_provider=context_provider)
                case ImageReferenceKind.DIRECT_LIST:
                    prompt_files._register_direct_list_images(image_reference=image_reference, context_provider=context_provider)
                    prompt_files._list_image_paths.append(image_reference.variable_path)
                case ImageReferenceKind.NESTED:
                    # Registered while rendering, by the `with_images` filter, which reads the registry
                    # from the context.
                    pass
        prompt_files._referenced_image_count = prompt_files._image_registry.image_count
        for document_reference in document_references:
            if _is_absent_optional(
                root_name=document_reference.root_name, is_optional=document_reference.is_optional, context_provider=context_provider
            ):
                continue
            if document_reference.is_read_from_items:
                item_documents = ItemFiles(
                    path=document_reference.variable_path, is_list=document_reference.kind == DocumentReferenceKind.DIRECT_LIST
                )
                if item_documents not in prompt_files._item_documents:
                    prompt_files._item_documents.append(item_documents)
                continue
            match document_reference.kind:
                case DocumentReferenceKind.DIRECT:
                    prompt_files._register_direct_document(document_reference=document_reference, context_provider=context_provider)
                case DocumentReferenceKind.DIRECT_LIST:
                    prompt_files._register_direct_list_documents(document_reference=document_reference, context_provider=context_provider)
                    prompt_files._list_document_paths.append(document_reference.variable_path)
        prompt_files._register_item_documents(context_provider=context_provider)
        return prompt_files

    @classmethod
    def make_from_registrations(cls, *, registrations: PromptFileRegistrations) -> Self:
        """Rebuild the registry an operator snapshot with `to_registrations`, as it stood before any template rendered.

        The images are registered again in their registry order, so each takes back the index it had, and the
        documents keep the order their tokens number them. The work policy is asked here again, since the operator that
        made the snapshot may be workflow code, which never asks it.

        Raises:
            WorkRefusedError: the work policy refuses the files the prompt references.
        """
        prompt_files = cls(dynamic_input_names=registrations.dynamic_input_names)
        prompt_files._count_referenced_files(added=registrations.referenced_file_count)
        for image_content in registrations.images:
            prompt_files._image_registry.register_image(image_content)
        prompt_files._referenced_image_count = len(registrations.images)
        prompt_files._image_registry_indices = dict(registrations.image_registry_indices)
        prompt_files._list_image_paths = list(registrations.list_image_paths)
        prompt_files._documents = dict(registrations.documents)
        prompt_files._list_document_paths = list(registrations.list_document_paths)
        prompt_files._missing_item_reasons = dict(registrations.missing_item_reasons)
        prompt_files._item_images = list(registrations.item_images)
        prompt_files._item_documents = list(registrations.item_documents)
        prompt_files._unnumbered_documents = dict(registrations.unnumbered_documents)
        prompt_files._unsendable_documents = dict(registrations.unsendable_documents)
        return prompt_files

    def to_registrations(self) -> PromptFileRegistrations:
        """Snapshot the registry before any template renders, for the leaf that renders them to rebuild it.

        Taken after a render, the snapshot would carry the nested images a `with_images` filter registered, and the
        leaf's render would register them again: snapshot first, render after.
        """
        return PromptFileRegistrations(
            images=self._image_registry.images,
            image_registry_indices=dict(self._image_registry_indices),
            list_image_paths=list(self._list_image_paths),
            documents=dict(self._documents),
            list_document_paths=list(self._list_document_paths),
            missing_item_reasons=dict(self._missing_item_reasons),
            item_images=list(self._item_images),
            item_documents=list(self._item_documents),
            unnumbered_documents=dict(self._unnumbered_documents),
            unsendable_documents=dict(self._unsendable_documents),
            dynamic_input_names=list(self._dynamic_input_names),
            referenced_file_count=self._referenced_file_count,
        )

    def template_params(self, *, extra_params: dict[str, Any] | None) -> dict[str, Any]:
        """The caller's parameters, plus the token each direct reference to an input holding one file renders as.

        The caller's dict is copied, never written to. A list gets no parameter, and neither does a dotted path: a template
        may loop over the one and read a field of the other, so the value stays in the context (`_put_file_lists`), and its
        token is printed where the template prints it.
        """
        params = dict(extra_params) if extra_params else {}
        for image_path, registry_index in self._image_registry_indices.items():
            if "[" in image_path or "." in image_path:
                continue
            params[image_path] = _image_token(registry_index=registry_index)
        for document_path, document_token in self._document_tokens_by_path().items():
            if "[" in document_path or "." in document_path or document_path in self._list_document_paths:
                continue
            params[document_path] = document_token
        return params

    def _image_list_tokens(self) -> dict[str, str]:
        """The token of each referenced list of images: its items' tokens joined, the reason of a missing one in its place."""
        tokens_by_path = {image_path: _image_token(registry_index=index) for image_path, index in self._image_registry_indices.items()}
        tokens_by_path |= self._missing_item_reasons
        return {
            list_path: ", ".join(list_tokens)
            for list_path in self._list_image_paths
            if (list_tokens := _items_by_position(list_path=list_path, by_path=tokens_by_path))
        }

    def _document_tokens_by_path(self) -> dict[str, str]:
        """The token of each referenced document, and of each referenced list of them, its items' tokens joined, the reason of
        a missing one in its place.
        """
        tokens_by_path = {document_path: f"[Document {document_index}]" for document_index, document_path in enumerate(self._documents, start=1)}
        printed_by_path = ChainMap(tokens_by_path, self._missing_item_reasons)
        for list_path in self._list_document_paths:
            list_tokens = _items_by_position(list_path=list_path, by_path=printed_by_path)
            if list_tokens:
                tokens_by_path[list_path] = "\n".join(list_tokens)
        return tokens_by_path

    def _put_file_lists(self, *, context: dict[str, Any]) -> list[tuple[FileListArtefact, str]]:
        """Have the context hold each referenced list input as its files' tokens print it, and return each with its token."""
        document_tokens_by_path = self._document_tokens_by_path()
        image_list_tokens = self._image_list_tokens()
        # An empty list has no token, and its text is empty.
        tokens_by_list = {list_path: image_list_tokens.get(list_path, "") for list_path in self._list_image_paths}
        tokens_by_list |= {list_path: document_tokens_by_path.get(list_path, "") for list_path in self._list_document_paths}
        file_lists: list[tuple[FileListArtefact, str]] = []
        for list_path, list_token in tokens_by_list.items():
            artefact = context.get(list_path)
            if isinstance(artefact, StuffArtefact):
                file_list = FileListArtefact.make_from_artefact(artefact=artefact, token=list_token)
                context[list_path] = file_list
                file_lists.append((file_list, list_token))
        return file_lists

    def _tokens_of_held_values(self, *, context_provider: ContextProviderAbstract, file_lists: list[tuple[FileListArtefact, str]]) -> DocumentTokens:
        """The tokens of the values the context keeps: the referenced lists, the documents in them, and the documents and the lists
        read through a dotted path, each found by the value itself. An image is found by the registry instead.
        """
        document_tokens = DocumentTokens()
        for file_list, list_token in file_lists:
            document_tokens.add(value=file_list, token=list_token)
        for list_path, list_token in self._image_list_tokens().items():
            if "." in list_path:
                document_tokens.add(value=context_provider.get_typed_object_or_attribute(name=list_path, accept_list=True), token=list_token)
        tokens_by_path = self._document_tokens_by_path()
        for list_path in self._list_document_paths:
            if list_path not in tokens_by_path:
                continue
            if "." in list_path:
                list_value = context_provider.get_typed_object_or_attribute(name=list_path, accept_list=True)
                document_tokens.add(value=list_value, token=tokens_by_path[list_path])
                document_items = _items_of_list(list_value=list_value)
            else:
                document_items = _slots_of_list_input(name=list_path, context_provider=context_provider)
            for list_position, document_item in enumerate(document_items, start=1):
                document_token = tokens_by_path.get(f"{list_path}[{list_position}]")
                if document_token is not None:
                    document_tokens.add(value=document_item, token=document_token)
        for document_path in self._documents:
            if "." in document_path and "[" not in document_path:
                document_tokens.add(value=context_provider.get_typed_object_or_attribute(name=document_path), token=tokens_by_path[document_path])
        for item_images in self._item_images:
            self._number_when_printed(
                item_files=item_images,
                content_class=ImageContent,
                separator=", ",
                context_provider=context_provider,
                document_tokens=document_tokens,
            )
        for item_documents in self._item_documents:
            self._number_when_printed(
                item_files=item_documents,
                content_class=DocumentContent,
                separator="\n",
                context_provider=context_provider,
                document_tokens=document_tokens,
            )
        return document_tokens

    def _number_when_printed(
        self,
        *,
        item_files: ItemFiles,
        content_class: type[ImageContent | DocumentContent],
        separator: str,
        context_provider: ContextProviderAbstract,
        document_tokens: DocumentTokens,
    ) -> None:
        """Have each value at a path crossing a list, a file or a list of them, take its token when a template prints it."""

        def add(*, value: Any, files_by_path: dict[str, Any]) -> None:
            document_tokens.add_when_printed(
                value=value,
                make_token=lambda: separator.join(
                    self._number_item_file(file_path=file_path, file_content=file_content) for file_path, file_content in files_by_path.items()
                ),
            )

        for value, files_by_path in _files_of_items(item_files=item_files, content_class=content_class, context_provider=context_provider):
            add(value=value, files_by_path=files_by_path)

    def _number_item_file(self, *, file_path: str, file_content: ImageContent | DocumentContent) -> str:
        """The token of a file read from an item, numbered after the last one of its kind unless it has its number.

        Raises:
            UnsendablePromptDocumentError: The document cannot be sent.
        """
        if isinstance(file_content, ImageContent):
            registry_index = self._image_registry.register_image(file_content)
            self._image_registry_indices.setdefault(file_path, registry_index)
            return _image_token(registry_index=registry_index)
        if file_path in self._unsendable_documents:
            problem = self._unsendable_documents[file_path]
            msg = f"The prompt prints the document '{file_path}', which cannot be sent: {problem.detail}"
            raise UnsendablePromptDocumentError(msg, problem=problem)
        if file_path not in self._documents:
            self._documents[file_path] = self._unnumbered_documents.pop(file_path)
        return f"[Document {list(self._documents).index(file_path) + 1}]"

    def _register_item_documents(self, *, context_provider: ContextProviderAbstract) -> None:
        """Find the documents at the paths crossing a list, which take no number yet. One a direct reference names keeps its own.

        Every one of them counts for the work policy, printed or not, since each may have to be converted before the render.
        """
        for item_documents in self._item_documents:
            for _, documents_by_path in _files_of_items(item_files=item_documents, content_class=DocumentContent, context_provider=context_provider):
                for document_path, document_content in documents_by_path.items():
                    if not document_content.url:
                        self._unsendable_documents[document_path] = _address_problem(document_path=document_path, reason=_NO_ADDRESS_REASON)
                    elif document_path not in self._documents and document_path not in self._unnumbered_documents:
                        try:
                            self._unnumbered_documents[document_path] = PromptDocumentFactory.make_prompt_document(
                                uri=document_content.url, mime_type=document_content.mime_type, input_name=document_path
                            )
                        except ValidationError:
                            # A prompt document refuses an address for its length alone. The error quotes the address, which is
                            # the run's data, so it is not carried along
                            self._unsendable_documents[document_path] = _address_problem(document_path=document_path, reason=_ADDRESS_TOO_LONG_REASON)
        if self._unnumbered_documents:
            self._count_referenced_files(added=len(self._unnumbered_documents))

    async def render(
        self,
        *,
        template_blueprint: TemplateBlueprint,
        context_provider: ContextProviderAbstract,
        extra_params: dict[str, Any],
        templating_style: TemplatingStyle,
        template_owner: TemplateOwner = TemplateOwner.METHOD,
    ) -> str:
        """Render one template against the context, its references substituted by `extra_params`.

        ``template_owner`` says who wrote the template, the method unless it is one of Pipelex's own, such as the
        structuring prompt, whose failure is then Pipelex's.

        A style declared on the blueprint wins over the resolved one, and is kept as a local: writing it
        onto the blueprint would mutate an object the pipe library holds and hands out.

        Raises:
            UndeclaredPromptFileError: when the template prints a file an input declared `Dynamic` holds.
            UnsendablePromptDocumentError: when the template prints, in a loop, a document that cannot be sent.
        """
        effective_style = template_blueprint.templating_style or templating_style

        context: dict[str, Any] = context_provider.generate_context()
        file_lists = self._put_file_lists(context=context)
        if extra_params:
            # A referenced list is what its name says, as a referenced file is, whatever parameter has the same name.
            list_names = {list_path for list_path in (*self._list_image_paths, *self._list_document_paths) if "." not in list_path}
            other_params = {name: value for name, value in extra_params.items() if name not in list_names}
            context = substitute_nested_in_context(context=context, extra_params=other_params)
        if template_blueprint.extra_context:
            context.update(**template_blueprint.extra_context)
        # The registry rides in the context for the `with_images`, `format` and `tag` filters.
        context[Jinja2ContextKey.IMAGE_REGISTRY] = self._image_registry

        finalize = self._image_registry.make_finalize() if self._image_registry.images else None
        document_tokens = self._tokens_of_held_values(context_provider=context_provider, file_lists=file_lists)
        if document_tokens:
            context[Jinja2ContextKey.DOCUMENT_TOKENS] = document_tokens
            finalize = document_tokens.make_finalize(next_finalize=finalize)
        undeclared_file_guard = UndeclaredFileGuard.make_for_inputs(
            context=context, dynamic_input_names=self._dynamic_input_names, presented_files=self._presented_files
        )
        if undeclared_file_guard is not None:
            context[Jinja2ContextKey.PRINT_GUARD] = undeclared_file_guard
            finalize = undeclared_file_guard.make_finalize(next_finalize=finalize)

        return await render_template(
            template=template_blueprint.template,
            category=template_blueprint.category,
            context=context,
            templating_style=effective_style,
            finalize=finalize,
            template_owner=template_owner,
        )

    def prompt_images(self) -> list[PromptImage]:
        """Every registered image in registry order, each keeping the format its preparation established.

        Carrying the MIME type lets the worker check the format instead of guessing it again, and carrying the input an
        image came from, the first path that registered it, lets a failed fetch of its URL, or a backend's refusal of the
        image, name that input. An image a filter registered while the template rendered carries the input the filter's
        value is, which the registry recorded, and none when the value was no input, such as a field of one.

        Raises:
            WorkRefusedError: the work policy refuses the prompt's files, once the images a filter registered are counted.
        """
        filter_image_count = self._image_registry.image_count - self._referenced_image_count
        if filter_image_count > 0:
            self._ask_for_files(file_count=self._referenced_file_count + filter_image_count)
        input_names: dict[int, str] = {}
        for image_path, registry_index in self._image_registry_indices.items():
            input_names.setdefault(registry_index, image_path)
        return [
            PromptImageFactory.make_prompt_image(
                uri=image.url,
                mime_type=image.mime_type,
                input_name=input_names.get(registry_index) or self._image_registry.input_name_of(index=registry_index),
            )
            for registry_index, image in enumerate(self._image_registry.images)
        ]

    def prompt_documents(self) -> list[PromptDocument]:
        """Every document the prompt sends, in the order its token numbers it: one a loop did not print is left out."""
        return list(self._documents.values())

    def _count_referenced_files(self, *, added: int) -> None:
        """Count files the prompt references, asking the work policy before they are numbered."""
        self._referenced_file_count += added
        self._ask_for_files(file_count=self._referenced_file_count)

    def _ask_for_files(self, *, file_count: int) -> None:
        if file_count > 0 and is_work_policy_askable():
            check_work(place=WorkPlace.PROMPT_FILES, amounts={WorkMeasure.ITEMS: file_count})

    def _register_direct_image(self, *, image_reference: ImageReference, context_provider: ContextProviderAbstract) -> None:
        try:
            if _is_field_without_file(
                variable_path=image_reference.variable_path, content_class=ImageContent, is_list=False, context_provider=context_provider
            ):
                return
            image_content = context_provider.get_typed_object_or_attribute(
                name=image_reference.variable_path,
                wanted_type=ImageContent,
                accept_list=False,
            )
        except ContextProviderError as exc:
            msg = f"Could not find image '{image_reference.variable_path}' in context: {exc}"
            raise PromptContentError(msg).with_error_code(CoreCode.RUNTIME_UNEXPECTED) from exc
        if not isinstance(image_content, ImageContent):
            msg = f"Image reference '{image_reference.variable_path}' is of type '{type(image_content).__name__}', expected ImageContent"
            raise PromptContentError(msg).with_error_code(CoreCode.METHOD_WIRING_INVALID)
        self._count_referenced_files(added=1)
        self._image_registry_indices[image_reference.variable_path] = self._image_registry.register_image(image_content)

    def _register_direct_list_images(self, *, image_reference: ImageReference, context_provider: ContextProviderAbstract) -> None:
        is_field = "." in image_reference.variable_path
        try:
            if _is_field_without_file(
                variable_path=image_reference.variable_path, content_class=ImageContent, is_list=True, context_provider=context_provider
            ):
                return
            image_items = _slots_when_some_are_missing(name=image_reference.variable_path, context_provider=context_provider)
            if image_items is None:
                image_items = context_provider.get_typed_object_or_attribute(
                    name=image_reference.variable_path,
                    # A field is checked against the type given as a whole, so a list held in one is asked for untyped: its items are
                    # checked below.
                    wanted_type=None if is_field else ImageContent,
                    accept_list=True,
                )
            if is_field:
                image_items = _items_of_list(list_value=image_items)
        except ContextProviderError as exc:
            msg = f"Could not find image list '{image_reference.variable_path}' in context: {exc}"
            raise PromptContentError(msg).with_error_code(CoreCode.RUNTIME_UNEXPECTED) from exc
        if not isinstance(image_items, (list, tuple)):
            msg = (
                f"Image list reference '{image_reference.variable_path}' is of type '{type(image_items).__name__}', "
                "expected list or tuple of ImageContent"
            )
            raise PromptContentError(msg).with_error_code(CoreCode.METHOD_WIRING_INVALID)
        listed_images = cast("list[Any] | tuple[Any, ...]", image_items)
        self._count_referenced_files(added=len([image_item for image_item in listed_images if not isinstance(image_item, GapContent)]))
        for list_position, image_item in enumerate(listed_images, start=1):
            if isinstance(image_item, GapContent):
                self._missing_item_reasons[f"{image_reference.variable_path}[{list_position}]"] = image_item.reason
                continue
            if not isinstance(image_item, ImageContent):
                msg = f"Item of '{image_reference.variable_path}' is of type '{type(image_item).__name__}', expected ImageContent"
                raise PromptContentError(msg).with_error_code(CoreCode.METHOD_WIRING_INVALID)
            # Keyed by the 1-based list position, numbered by the registry index.
            self._image_registry_indices[f"{image_reference.variable_path}[{list_position}]"] = self._image_registry.register_image(image_item)

    def _register_direct_document(self, *, document_reference: DocumentReference, context_provider: ContextProviderAbstract) -> None:
        try:
            if _is_field_without_file(
                variable_path=document_reference.variable_path, content_class=DocumentContent, is_list=False, context_provider=context_provider
            ):
                return
            document_content = context_provider.get_typed_object_or_attribute(
                name=document_reference.variable_path,
                wanted_type=DocumentContent,
                accept_list=False,
            )
        except ContextProviderError as exc:
            msg = f"Could not find document '{document_reference.variable_path}' in context: {exc}"
            raise PromptContentError(msg).with_error_code(CoreCode.RUNTIME_UNEXPECTED) from exc
        if not isinstance(document_content, DocumentContent):
            msg = f"Document reference '{document_reference.variable_path}' is of type '{type(document_content).__name__}', expected DocumentContent"
            raise PromptContentError(msg).with_error_code(CoreCode.METHOD_WIRING_INVALID)
        self._count_referenced_files(added=1)
        self._documents[document_reference.variable_path] = PromptDocumentFactory.make_prompt_document(
            uri=document_content.url,
            mime_type=document_content.mime_type,
            input_name=document_reference.variable_path,
        )

    def _register_direct_list_documents(self, *, document_reference: DocumentReference, context_provider: ContextProviderAbstract) -> None:
        is_field = "." in document_reference.variable_path
        try:
            if _is_field_without_file(
                variable_path=document_reference.variable_path, content_class=DocumentContent, is_list=True, context_provider=context_provider
            ):
                return
            document_items = _slots_when_some_are_missing(name=document_reference.variable_path, context_provider=context_provider)
            if document_items is None:
                document_items = context_provider.get_typed_object_or_attribute(
                    name=document_reference.variable_path,
                    # A field is checked against the type given as a whole, so a list held in one is asked for untyped: its items are
                    # checked below.
                    wanted_type=None if is_field else DocumentContent,
                    accept_list=True,
                )
            if is_field:
                document_items = _items_of_list(list_value=document_items)
        except ContextProviderError as exc:
            msg = f"Could not find document list '{document_reference.variable_path}' in context: {exc}"
            raise PromptContentError(msg).with_error_code(CoreCode.RUNTIME_UNEXPECTED) from exc
        if not isinstance(document_items, (list, tuple)):
            msg = (
                f"Document list reference '{document_reference.variable_path}' is of type '{type(document_items).__name__}', "
                "expected list or tuple of DocumentContent"
            )
            raise PromptContentError(msg).with_error_code(CoreCode.METHOD_WIRING_INVALID)
        listed_documents = cast("list[Any] | tuple[Any, ...]", document_items)
        self._count_referenced_files(added=len([document_item for document_item in listed_documents if not isinstance(document_item, GapContent)]))
        for list_position, document_item in enumerate(listed_documents, start=1):
            if isinstance(document_item, GapContent):
                self._missing_item_reasons[f"{document_reference.variable_path}[{list_position}]"] = document_item.reason
                continue
            if not isinstance(document_item, DocumentContent):
                msg = f"Item of '{document_reference.variable_path}' is of type '{type(document_item).__name__}', expected DocumentContent"
                raise PromptContentError(msg).with_error_code(CoreCode.METHOD_WIRING_INVALID)
            document_path = f"{document_reference.variable_path}[{list_position}]"
            self._documents[document_path] = PromptDocumentFactory.make_prompt_document(
                uri=document_item.url,
                mime_type=document_item.mime_type,
                input_name=document_path,
            )


def _image_token(*, registry_index: int) -> str:
    return f"[Image {registry_index + 1}]"


def _items_by_position(*, list_path: str, by_path: Mapping[str, _ItemT]) -> list[_ItemT]:
    """What is held for each item of a referenced list, whose items are keyed `album[1]`, `album[2]` and on, in their order."""
    held_items: list[_ItemT] = []
    while (item_path := f"{list_path}[{len(held_items) + 1}]") in by_path:
        held_items.append(by_path[item_path])
    return held_items


def _slots_of_list_input(*, name: str, context_provider: ContextProviderAbstract) -> list[Any]:
    """Every slot of a list that is an input itself, a missing item's gap included. Any other value has none."""
    content = context_provider.get_typed_object_or_attribute(name=name, wanted_type=ListContent, accept_list=True)
    return cast("list[Any]", content) if isinstance(content, list) else []


def _slots_when_some_are_missing(*, name: str, context_provider: ContextProviderAbstract) -> list[Any] | None:
    """Every slot of a list input when some of its items are missing, or when it has none, which names no file. `None` for any
    other input and for a field of one.
    """
    if "." in name:
        return None
    try:
        content = context_provider.get_typed_object_or_attribute(name=name, wanted_type=ListContent, accept_list=True)
    except ContextProviderError:
        return None
    if not isinstance(content, list):
        return None
    slots = cast("list[Any]", content)
    return slots if not slots or any(isinstance(slot, GapContent) for slot in slots) else None


def _items_of_list(*, list_value: Any) -> Any:
    """The items that exist of a list held in a field, as a plain list whether the field holds one or a `ListContent`."""
    return cast("ListContent[Any]", list_value).values if isinstance(list_value, ListContent) else list_value


def _is_field_without_file(
    *, variable_path: str, content_class: type[ImageContent | DocumentContent], is_list: bool, context_provider: ContextProviderAbstract
) -> bool:
    """Whether a dotted reference reads a field that holds no file of its kind in this run, which the template then prints as any other value.

    A structure's fields may be optional, so the field, or a structure on the way to it, may hold nothing; and a field
    typed by a union (`DocumentContent | TextContent`) may hold the member that is no file, or, on the way to it,
    the member that has no such field.
    """
    segments = variable_path.split(".")
    if len(segments) == 1:
        return False
    field_value: Any = None
    for depth in range(2, len(segments) + 1):
        if depth > 2 and not hasattr(field_value, segments[depth - 1]):
            return True
        field_value = context_provider.get_typed_object_or_attribute(name=".".join(segments[:depth]), accept_list=True)
        if field_value is None:
            return True
    if not is_list:
        return not isinstance(field_value, content_class)
    file_items = _items_of_list(list_value=field_value)
    if not isinstance(file_items, (list, tuple)):
        return True
    return not all(isinstance(file_item, content_class) for file_item in cast("list[Any] | tuple[Any, ...]", file_items))


def _files_of_items(
    *, item_files: ItemFiles, content_class: type[ImageContent | DocumentContent], context_provider: ContextProviderAbstract
) -> list[tuple[Any, dict[str, Any]]]:
    """Each value a path crossing a list reaches, a file of the kind or a list of them, with its files keyed by their place.

    A missing item, a field holding nothing and the member of a union that is no such file reach none, and the template prints
    them as any other value. A list's items are keyed as a template looping over it reaches them, `claims[2].annexes[1]`.
    """
    found: list[tuple[Any, dict[str, Any]]] = []
    for value_path, value in _values_at(path=item_files.path, context_provider=context_provider):
        if not item_files.is_list:
            if isinstance(value, content_class):
                found.append((value, {value_path: value}))
            continue
        held_items = _items_of_list(list_value=value)
        if not isinstance(held_items, (list, tuple)):
            continue
        file_items = cast("list[Any] | tuple[Any, ...]", held_items)
        if all(isinstance(file_item, content_class) for file_item in file_items):
            found.append((value, {f"{value_path}[{position}]": file_item for position, file_item in enumerate(file_items, start=1)}))
    return found


def _address_problem(*, document_path: str, reason: str) -> PipelexProblem:
    """What is wrong with a document whose address cannot be sent, naming the item that holds it."""
    return make_problem(
        code=CoreCode.INPUT_FILE_UNREADABLE,
        view=ProblemView.OPERATOR,
        params={"input": document_path, "file_type": UNKNOWN_FILE_TYPE, "reason": reason},
        location=make_location(input_name=document_path),
    )


def _values_at(*, path: str, context_provider: ContextProviderAbstract) -> list[tuple[str, Any]]:
    """The values at a path crossing a list, each with its place, `claims[2].form` for the second value of `claims[].form`.

    Raises:
        PromptContentError: The input the path starts from is not in the context, or the path reads a private field.
    """
    # The path is walked with `getattr`, which follows any name: refuse the private ones
    if private_segment := find_private_path_segment(path=path):
        msg = f"The file reference '{path}' reads '{private_segment}', which starts with an underscore: a path reads public fields only"
        raise PromptContentError(msg).with_error_code(CoreCode.METHOD_TEMPLATE_PRIVATE_NAME)
    root_name, *segments = split_path_segments(path=path)
    try:
        if segments[0] == LIST_ITEM_SEGMENT:
            # Every slot counts, a missing item's included, so an item's place is the one the caller gave it
            slots = _slots_of_list_input(name=root_name, context_provider=context_provider)
            held_values = [(f"{root_name}[{position}]", slot) for position, slot in enumerate(slots, start=1)]
            segments = segments[1:]
        else:
            held_values = [(root_name, context_provider.get_typed_object_or_attribute(name=root_name))]
    except ContextProviderError as exc:
        msg = f"Could not find '{root_name}', whose items the prompt reads files from, in context: {exc}"
        raise PromptContentError(msg).with_error_code(CoreCode.RUNTIME_UNEXPECTED) from exc
    for segment in segments:
        next_values: list[tuple[str, Any]] = []
        for value_path, value in held_values:
            if segment != LIST_ITEM_SEGMENT:
                next_values.append((f"{value_path}.{segment}", getattr(value, segment, None)))
                continue
            held_items = _items_of_list(list_value=value)
            if isinstance(held_items, (list, tuple)):
                list_items = cast("list[Any] | tuple[Any, ...]", held_items)
                next_values.extend((f"{value_path}[{position}]", list_item) for position, list_item in enumerate(list_items, start=1))
        held_values = next_values
    return held_values


def _is_absent_optional(*, root_name: str, is_optional: bool, context_provider: ContextProviderAbstract) -> bool:
    """Whether a reference reads an optional input the run was not given, which the prompt then leaves out.

    Only the root input's absence counts: a dotted path into a structure that is present resolves as usual.
    """
    return is_optional and not context_provider.is_variable_present(name=root_name)
