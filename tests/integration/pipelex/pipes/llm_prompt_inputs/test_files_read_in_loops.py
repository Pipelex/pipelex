"""A file a prompt prints in a loop is sent, numbered where it is printed, whether an image or a document."""

from collections.abc import Callable
from typing import Any, cast

import pytest
from mthds.protocol.problem.registry import CoreCode

from pipelex.cogt.document.prompt_document import PromptDocument, PromptDocumentUri
from pipelex.cogt.image.prompt_image import PromptImageUri
from pipelex.cogt.llm.llm_prompt import LLMPrompt
from pipelex.cogt.templating.prompt_file_registrations import PromptFileRegistrations
from pipelex.cogt.templating.template_blueprint import TemplateBlueprint
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.absence import AbsenceKind, AbsenceRecord
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.gap_content import GapContent
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.structured_content import StructuredContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.core.stuffs.text_content import TextContent
from pipelex.errors.problem import ProblemView
from pipelex.interpreter_hub import get_concept_library, get_library_manager, get_native_concept, get_required_concept, get_required_pipe
from pipelex.kernel.exceptions import PromptContentError, UnsendablePromptDocumentError
from pipelex.kernel.prompt_assembly import PromptFiles, UserPromptContent, assemble_user_prompt
from pipelex.kernel.prompt_references import DocumentReference, DocumentReferenceKind, ImageReference, ImageReferenceKind
from pipelex.kernel.templating_style_ops import resolve_templating_style
from pipelex.mthds_parsing.parser import MthdsParser
from pipelex.pipe_operators.img_gen.pipe_img_gen import PipeImgGen
from pipelex.pipe_operators.llm.pipe_llm import PipeLLM
from pipelex.pipe_operators.shared.template_file_references import analyze_template_file_references
from pipelex.runtime_hub import get_class_registry
from pipelex.tools.jinja2.template_category import TemplateCategory
from pipelex.tools.misc.http_utils import URL_MAX_LENGTH

_BUNDLE = """
domain = "invented_claims"
description = "Invented insurance claims"

[concept.Claim]
description = "A claim and its files"
[concept.Claim.structure]
name = { type = "text", description = "The name", required = true }
form = { type = "concept", concept_ref = "native.Document", description = "The form" }
photo = { type = "concept", concept_ref = "native.Image", description = "The photo" }
annexes = { type = "list", item_type = "concept", item_concept_ref = "native.Document", description = "The annexes" }
views = { type = "list", item_type = "concept", item_concept_ref = "native.Image", description = "The views" }

[concept.Folder]
description = "A folder of claims"
[concept.Folder.structure]
cover = { type = "concept", concept_ref = "native.Document", description = "The cover letter" }
claims = { type = "list", item_type = "concept", item_concept_ref = "invented_claims.Claim", description = "The claims" }

[pipe.read_files]
type = "PipeLLM"
description = "Reads the files"
inputs = { files = "INPUT_SPEC" }
output = "Text"
system_prompt = '''SYSTEM'''
prompt = '''PROMPT'''
"""

_GAP = GapContent(record=AbsenceRecord(variable_name="files", kind=AbsenceKind.NOT_PROVIDED, reason="lost in the mail"))


def _url(name: str) -> str:
    return f"https://example.com/{name}"


def _claim(name: str) -> dict[str, Any]:
    return {
        "name": name,
        "form": {"url": _url(f"{name}.pdf"), "title": f"form {name}"},
        "photo": {"url": _url(f"{name}.png")},
        "annexes": [{"url": _url(f"{name}-1.pdf")}, {"url": _url(f"{name}-2.pdf")}],
        "views": [{"url": _url(f"{name}-1.png")}, {"url": _url(f"{name}-2.png")}],
    }


_CLAIMS = [_claim("a"), _claim("b")]


async def _prompt(*, library_id: str, prompt: str, files: Any, input_spec: str, system_prompt: str = "Read.") -> LLMPrompt:
    source = _BUNDLE.replace("INPUT_SPEC", input_spec).replace("SYSTEM", system_prompt).replace("PROMPT", prompt)
    blueprint = MthdsParser.make_pipelex_bundle_blueprint(mthds_content=source, mthds_source="claims.mthds")
    get_library_manager().load_from_blueprints(library_id=library_id, blueprints=[blueprint])
    pipe_llm = get_required_pipe("invented_claims.read_files")
    assert isinstance(pipe_llm, PipeLLM)
    concept = get_required_concept(concept_ref=f"invented_claims.{input_spec.rstrip('?[]')}")
    structure_class = get_concept_library().get_structure_class(concept=concept)
    content = (
        ListContent(items=[item if isinstance(item, GapContent) else structure_class.model_validate(item) for item in cast("list[Any]", files)])
        if isinstance(files, list)
        else structure_class.model_validate(files)
    )
    return await pipe_llm.llm_prompt_spec.make_llm_prompt(
        templating_style=resolve_templating_style(authored=pipe_llm.templating_style),
        output_concept_ref="Text",
        context_provider=WorkingMemoryFactory.make_from_single_stuff(stuff=StuffFactory.make_stuff(concept=concept, content=content, name="files")),
    )


def _names_of(*, documents: list[PromptDocument] | None) -> list[str]:
    return [document.uri.rsplit("/", 1)[-1] for document in documents or [] if isinstance(document, PromptDocumentUri)]


def _sent(*, llm_prompt: LLMPrompt) -> list[str]:
    """The name of each image sent, then of each document, in the order their tokens number them."""
    images = [image.uri.rsplit("/", 1)[-1] for image in llm_prompt.user_images or [] if isinstance(image, PromptImageUri)]
    return images + _names_of(documents=llm_prompt.user_documents)


class ProofBySeveralFiles(StructuredContent):
    """A field that holds one file or a list of them, which only a class written in Python can declare."""

    proof: DocumentContent | list[DocumentContent] | None = None
    view: ImageContent | list[ImageContent] | None = None


class _Exhibit(StructuredContent):
    proof: DocumentContent | TextContent | None = None
    pages: ListContent[DocumentContent] | None = None
    photo: ImageContent | None = None


@pytest.mark.asyncio(loop_scope="class")
class TestFilesReadInLoops:
    @pytest.mark.parametrize(
        ("topic", "prompt", "expected_text", "expected_files"),
        [
            ("document", "{% for c in files %}{{ c.name }}: {{ c.form }}; {% endfor %}", "a: [Document 1]; b: [Document 2]; ", ["a.pdf", "b.pdf"]),
            ("document inline", "{% for c in files %}$c.form; {% endfor %}", "[Document 1]; [Document 2]; ", ["a.pdf", "b.pdf"]),
            (
                "document as a block",
                "{% for c in files %}\n@c.form\n{% endfor %}",
                "\n<c.form>\n[Document 1]\n</c.form>\n\n<c.form>\n[Document 2]\n</c.form>\n",
                ["a.pdf", "b.pdf"],
            ),
            ("image", "{% for c in files %}{{ c.name }}: {{ c.photo }}; {% endfor %}", "a: [Image 1]; b: [Image 2]; ", ["a.png", "b.png"]),
            ("image inline", "{% for c in files %}$c.photo; {% endfor %}", "[Image 1]; [Image 2]; ", ["a.png", "b.png"]),
            ("image with its filter", "{% for c in files %}{{ c.photo|with_images }} {% endfor %}", "[Image 1] [Image 2] ", ["a.png", "b.png"]),
            (
                "image with and without its filter",
                "{% for c in files %}{{ c.photo|with_images }}{{ c.photo }} {% endfor %}",
                "[Image 1][Image 1] [Image 2][Image 2] ",
                ["a.png", "b.png"],
            ),
            (
                "list of documents",
                "{% for c in files %}{{ c.annexes }};{% endfor %}",
                "[Document 1]\n[Document 2];[Document 3]\n[Document 4];",
                ["a-1.pdf", "a-2.pdf", "b-1.pdf", "b-2.pdf"],
            ),
            (
                "list of images",
                "{% for c in files %}{{ c.views }};{% endfor %}",
                "[Image 1], [Image 2];[Image 3], [Image 4];",
                ["a-1.png", "a-2.png", "b-1.png", "b-2.png"],
            ),
            (
                "nested loop, both kinds",
                "{% for c in files %}{% for x in c.annexes %}{{ x }}{% endfor %}{% for v in c.views %}{{ v }}{% endfor %};{% endfor %}",
                "[Document 1][Document 2][Image 1][Image 2];[Document 3][Document 4][Image 3][Image 4];",
                ["a-1.png", "a-2.png", "b-1.png", "b-2.png", "a-1.pdf", "a-2.pdf", "b-1.pdf", "b-2.pdf"],
            ),
            (
                "list printed and looped over in a loop",
                "{% for c in files %}{% for x in c.annexes %}{{ x }}{% endfor %}={{ c.annexes }};{% endfor %}",
                "[Document 1][Document 2]=[Document 1]\n[Document 2];[Document 3][Document 4]=[Document 3]\n[Document 4];",
                ["a-1.pdf", "a-2.pdf", "b-1.pdf", "b-2.pdf"],
            ),
            (
                "only the items the loop keeps, numbered without a hole",
                "{% for c in files if c.name == 'b' %}{{ c.form }}{{ c.photo }}{% endfor %}",
                "[Document 1][Image 1]",
                ["b.png", "b.pdf"],
            ),
            ("only the branch taken", "{% for c in files %}{% if c.name == 'b' %}{{ c.form }}{% endif %}{% endfor %}", "[Document 1]", ["b.pdf"]),
            (
                "in the order printed",
                "{% for c in files|reverse %}{% endfor %}{% for c in files %}{{ c.form }}{% endfor %}{% for c in files %}{{ c.form }}{% endfor %}",
                "[Document 1][Document 2][Document 1][Document 2]",
                ["a.pdf", "b.pdf"],
            ),
            ("given a name", "{% for c in files %}{% set form = c.form %}{{ form }}{% endfor %}", "[Document 1][Document 2]", ["a.pdf", "b.pdf"]),
            ("a text of the document", "{% for c in files %}{{ c.form.title }} {% endfor %}", "form a form b ", []),
            ("only asked for", "{% for c in files %}{% if c.form and c.photo %}{{ c.name }}{% endif %}{% endfor %}", "ab", []),
            ("counted", "{% for c in files %}{{ c.annexes|length }}{% endfor %}", "22", []),
        ],
    )
    async def test_a_file_printed_in_a_loop_over_structures_is_sent(
        self, load_empty_library: Callable[[], str], topic: str, prompt: str, expected_text: str, expected_files: list[str]
    ) -> None:
        llm_prompt = await _prompt(library_id=load_empty_library(), prompt=prompt, files=_CLAIMS, input_spec="Claim[]")

        assert llm_prompt.user_text == expected_text, topic
        assert _sent(llm_prompt=llm_prompt) == expected_files, topic

    @pytest.mark.parametrize(
        ("topic", "input_spec", "prompt", "files", "expected_text", "expected_files"),
        [
            (
                "a list held by one structure",
                "Claim",
                "{% for x in files.annexes %}{{ x }}{% endfor %}",
                _claim("a"),
                "[Document 1][Document 2]",
                ["a-1.pdf", "a-2.pdf"],
            ),
            (
                "a list printed whole after its loop keeps its numbers",
                "Claim",
                "{% for x in files.annexes %}{{ x }}{% endfor %} $files.annexes",
                _claim("a"),
                "[Document 1][Document 2] [Document 1]\n[Document 2]",
                ["a-1.pdf", "a-2.pdf"],
            ),
            (
                "a direct file comes before the ones a loop prints",
                "Folder",
                "{% for c in files.claims %}{{ c.form }}{% endfor %} $files.cover",
                {"cover": {"url": _url("cover.pdf")}, "claims": _CLAIMS},
                "[Document 2][Document 3] [Document 1]",
                ["cover.pdf", "a.pdf", "b.pdf"],
            ),
            (
                "an absent field",
                "Claim[]",
                "{% for c in files %}{% if c.form %}{{ c.form }}{% else %}none{% endif %};{% endfor %}",
                [{"name": "bare"}, _claim("b")],
                "none;[Document 1];",
                ["b.pdf"],
            ),
            ("an empty list", "Claim[]", "Files:{% for c in files %}{{ c.form }}{% endfor %}", [], "Files:", []),
            (
                "a missing item",
                "Claim?[]",
                "{% for c in files %}{% if c %}{{ c.form }}{% else %}lost{% endif %};{% endfor %}",
                [_claim("a"), _GAP, _claim("b")],
                "[Document 1];lost;[Document 2];",
                ["a.pdf", "b.pdf"],
            ),
        ],
    )
    async def test_the_shape_of_the_input_decides_which_files_there_are(
        self,
        load_empty_library: Callable[[], str],
        topic: str,
        input_spec: str,
        prompt: str,
        files: Any,
        expected_text: str,
        expected_files: list[str],
    ) -> None:
        llm_prompt = await _prompt(library_id=load_empty_library(), prompt=prompt, files=files, input_spec=input_spec)

        assert llm_prompt.user_text == expected_text, topic
        assert _sent(llm_prompt=llm_prompt) == expected_files, topic

    async def test_the_system_prompt_and_the_prompt_number_one_sequence(self, load_empty_library: Callable[[], str]) -> None:
        llm_prompt = await _prompt(
            library_id=load_empty_library(),
            system_prompt="{% for c in files if c.name == 'b' %}{{ c.form }}{{ c.photo }}{% endfor %}",
            prompt="{% for c in files %}{{ c.form }}{{ c.photo }} {% endfor %}",
            files=_CLAIMS,
            input_spec="Claim[]",
        )

        assert llm_prompt.system_text == "[Document 1][Image 1]"
        assert llm_prompt.user_text == "[Document 2][Image 2] [Document 1][Image 1] "
        assert _sent(llm_prompt=llm_prompt) == ["b.png", "a.png", "b.pdf", "a.pdf"]

    async def test_a_sent_file_names_the_item_it_came_from(self, load_empty_library: Callable[[], str]) -> None:
        llm_prompt = await _prompt(
            library_id=load_empty_library(),
            prompt="{% for c in files if c.name == 'b' %}{{ c.annexes }}{{ c.photo }}{% endfor %}",
            files=_CLAIMS,
            input_spec="Claim[]",
        )

        assert [document.input_name for document in llm_prompt.user_documents or [] if isinstance(document, PromptDocumentUri)] == [
            "files[2].annexes[1]",
            "files[2].annexes[2]",
        ]
        assert [image.input_name for image in llm_prompt.user_images or [] if isinstance(image, PromptImageUri)] == ["files[2].photo"]

    @pytest.mark.parametrize(
        ("address", "reason"),
        [
            pytest.param("", "no_address", id="none"),
            pytest.param("https://example.com/a.pdf?signature=" + "x" * URL_MAX_LENGTH, "address_too_long", id="too long"),
        ],
    )
    async def test_a_document_whose_address_cannot_be_sent_fails_the_prompt_only_when_printed(
        self, load_empty_library: Callable[[], str], address: str, reason: str
    ) -> None:
        files = [_claim("a") | {"form": {"url": address}}, _claim("b")]

        guarded = await _prompt(
            library_id=load_empty_library(),
            prompt="{% for c in files %}{% if loop.last %}{{ c.form }}{% endif %}{% endfor %}",
            files=files,
            input_spec="Claim[]",
        )
        assert guarded.user_text == "[Document 1]"
        assert _sent(llm_prompt=guarded) == ["b.pdf"]

        with pytest.raises(UnsendablePromptDocumentError) as exc_info:
            await _prompt(library_id=load_empty_library(), prompt="{% for c in files %}{{ c.form }}{% endfor %}", files=files, input_spec="Claim[]")
        problem = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert problem.params is not None
        assert problem.params.model_dump()["reason"] == reason
        assert problem.code == CoreCode.INPUT_FILE_UNREADABLE
        assert problem.location is not None
        assert problem.location.input == "files[1].form"

    async def test_a_field_holding_one_file_or_a_list_sends_both(self, load_empty_library: Callable[[], str]) -> None:
        library_id = load_empty_library()
        get_class_registry().register_class(ProofBySeveralFiles)
        source = """
domain = "invented_proofs"
description = "Invented proofs"

[concept.ProofBySeveralFiles]
description = "A proof"
structure = "ProofBySeveralFiles"

[pipe.draw_proofs]
type = "PipeImgGen"
description = "Draws from the views"
inputs = { proofs = "ProofBySeveralFiles[]" }
output = "Image"
prompt = "{% for p in proofs %}{{ p.view }};{% endfor %}"
"""
        blueprint = MthdsParser.make_pipelex_bundle_blueprint(mthds_content=source, mthds_source="proofs.mthds")
        get_library_manager().load_from_blueprints(library_id=library_id, blueprints=[blueprint])
        template = "{% for p in proofs %}{{ p.proof }} {{ p.view }};{% endfor %}"
        references = analyze_template_file_references(
            template_source=template, input_specs={"proofs": "ProofBySeveralFiles[]"}, domain_code="invented_proofs"
        )
        proofs = ListContent[ProofBySeveralFiles](
            items=[
                ProofBySeveralFiles(proof=DocumentContent(url=_url("a.pdf")), view=ImageContent(url=_url("a.png"))),
                ProofBySeveralFiles(
                    proof=[DocumentContent(url=_url("b-1.pdf")), DocumentContent(url=_url("b-2.pdf"))],
                    view=[ImageContent(url=_url("b-1.png")), ImageContent(url=_url("b-2.png"))],
                ),
            ]
        )

        assembled = await assemble_user_prompt(
            prompt_content=UserPromptContent(
                template=TemplateBlueprint(template=template, category=TemplateCategory.LLM_PROMPT),
                image_references=references.image_references,
                document_references=references.document_references,
            ),
            context_provider=WorkingMemoryFactory.make_from_single_stuff(
                stuff=StuffFactory.make_stuff(
                    concept=get_required_concept(concept_ref="invented_proofs.ProofBySeveralFiles"), content=proofs, name="proofs"
                )
            ),
            templating_style=resolve_templating_style(authored=None),
        )

        assert assembled.text == "[Document 1] [Image 1];[Document 2]\n[Document 3] [Image 2], [Image 3];"
        assert _names_of(documents=assembled.documents) == ["a.pdf", "b-1.pdf", "b-2.pdf"]
        assert len(assembled.images) == 3

        pipe = get_required_pipe("invented_proofs.draw_proofs")
        assert isinstance(pipe, PipeImgGen)
        kinds = [(reference.variable_path, reference.kind) for reference in pipe.img_gen_prompt_blueprint.image_references or []]
        assert kinds == [("proofs[].view", ImageReferenceKind.DIRECT), ("proofs[].view", ImageReferenceKind.DIRECT_LIST)]

    async def test_a_path_crossing_a_list_reads_public_fields_only(self, load_empty_library: Callable[[], str]) -> None:
        load_empty_library()
        memory = WorkingMemoryFactory.make_from_single_stuff(
            stuff=StuffFactory.make_stuff(
                concept=get_native_concept(native_concept=NativeConceptCode.ANYTHING),
                content=ListContent[TextContent](items=[TextContent(text="a")]),
                name="claims",
            )
        )

        with pytest.raises(PromptContentError) as exc_info:
            PromptFiles.make_from_references(
                context_provider=memory,
                image_references=[],
                document_references=[DocumentReference(variable_path="claims[]._form", kind=DocumentReferenceKind.DIRECT)],
            )

        assert exc_info.value.to_problem(view=ProblemView.OPERATOR).code == CoreCode.METHOD_TEMPLATE_PRIVATE_NAME

    async def test_the_leaf_sends_the_prepared_document_of_the_items_it_prints(self, load_empty_library: Callable[[], str]) -> None:
        """The operator prepares every document a loop may print, and the leaf, given them as JSON, sends those it does."""
        load_empty_library()
        exhibits = ListContent[_Exhibit](
            items=[
                _Exhibit(proof=DocumentContent(url=_url("a.docx")), photo=ImageContent(url=_url("a.png"))),
                _Exhibit(proof=TextContent(text="a witness")),
                _Exhibit(proof=DocumentContent(url=_url("c.docx")), pages=ListContent(items=[DocumentContent(url=_url("c-1.docx"))])),
            ]
        )
        memory = WorkingMemoryFactory.make_from_single_stuff(
            stuff=StuffFactory.make_stuff(concept=get_native_concept(NativeConceptCode.ANYTHING), content=exhibits, name="exhibits")
        )
        registered = PromptFiles.make_from_references(
            context_provider=memory,
            image_references=[ImageReference(variable_path="exhibits[].photo", kind=ImageReferenceKind.DIRECT)],
            document_references=[
                DocumentReference(variable_path="exhibits[].proof", kind=DocumentReferenceKind.DIRECT),
                DocumentReference(variable_path="exhibits[].pages", kind=DocumentReferenceKind.DIRECT_LIST),
            ],
        ).to_registrations()
        assert _names_of(documents=list(registered.unnumbered_documents.values())) == ["a.docx", "c.docx", "c-1.docx"]
        prepared = registered.with_unnumbered_documents(
            documents={
                document_path: document.model_copy(update={"uri": document.uri.replace(".docx", ".pdf")})
                for document_path, document in registered.unnumbered_documents.items()
                if isinstance(document, PromptDocumentUri)
            },
            problems={},
        )

        leaf_files = PromptFiles.make_from_registrations(
            registrations=PromptFileRegistrations.model_validate_json(prepared.model_dump_json()),
        )
        text = await leaf_files.render(
            template_blueprint=TemplateBlueprint(
                template="{% for x in exhibits %}{% if not loop.first %}{{ x.proof }} {{ x.pages }}|{% endif %}{% endfor %}",
                category=TemplateCategory.LLM_PROMPT,
            ),
            context_provider=memory,
            extra_params={},
            templating_style=resolve_templating_style(authored=None),
        )

        assert text == "a witness None|[Document 1] [Document 2]|"
        assert _names_of(documents=leaf_files.prompt_documents()) == ["c.pdf", "c-1.pdf"]
        assert leaf_files.prompt_images() == []
