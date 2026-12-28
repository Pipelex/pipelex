"""The checks a method load makes take time in proportion to what the method declares.

Each check runs on a declaration so large that comparing every element with every other one would take minutes, under a
time limit no other cause reaches, and gives the answer it gives on a small one.
"""

import time

import pytest

from pipelex.cogt.doc_gen.doc_gen_format import DocGenFormat
from pipelex.cogt.doc_gen.table_fill import TableFill
from pipelex.cogt.judgment.judgment_models import RatingLevel, RatingQuestion
from pipelex.core.concepts.choice_options import parse_choices
from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.pipes.exceptions import PipeValidationError
from pipelex.core.pipes.inputs.input_stuff_specs import InputStuffSpecs
from pipelex.core.pipes.stuff_spec.stuff_spec import StuffSpec
from pipelex.language.contract_facts import pattern_compile_error
from pipelex.mthds_parsing.exceptions import MthdsParserError
from pipelex.mthds_parsing.parser import MthdsParser
from pipelex.pipe_controllers.binding.binding_step import make_private_binding_name
from pipelex.pipe_machinery.validation import validate_input_names
from pipelex.pipe_operators.doc_gen.pipe_doc_gen_blueprint import PipeDocGenBlueprint
from pipelex.pipe_operators.doc_gen.template_asset_check import literal_template_urls, stylesheet_urls
from pipelex.pipe_operators.judge.pipe_judge_blueprint import JudgeRatingLevel, PipeJudgeBlueprint
from pipelex.pipe_signature.pipe_signature import PipeSignature


@pytest.mark.timeout(60)
class TestLargeMethodLoads:
    def test_many_dotted_inputs_beside_their_root(self) -> None:
        input_specs = {"invoice": "Invoice", **{f"invoice.line_{line_index}": "Text" for line_index in range(20_000)}}

        with pytest.raises(PipeValidationError) as exc_info:
            validate_input_names(input_specs=input_specs)

        assert exc_info.value.redundant_input_name == "invoice.line_0"

    def test_a_pipe_of_many_inputs(self) -> None:
        text_spec = StuffSpec(concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.TEXT))
        signature = PipeSignature(
            code="read_form",
            domain_code="forms",
            description="Read a long form",
            inputs=InputStuffSpecs(root={f"answer_{answer_index}": text_spec for answer_index in range(150_000)}),
            output=text_spec,
        )

        signature.generic_validate_inputs_with_library()

    def test_a_table_update_matching_on_many_fields(self) -> None:
        fields = [f"field_{field_index}" for field_index in range(150_000)]

        blueprint = PipeDocGenBlueprint(
            description="Update a price list",
            inputs={"prices": "Text[]"},
            output="Document",
            format=DocGenFormat.XLSX,
            template_file="prices.xlsx",
            table_fill=TableFill.UPDATE,
            match_on=fields,
        )

        assert blueprint.match_on == fields

    def test_a_rating_scale_of_many_levels(self) -> None:
        labels = [f"level {level_index}" for level_index in range(150_000)]

        question = RatingQuestion(instructions="How much?", levels=[RatingLevel(label=label) for label in labels])
        blueprint = PipeJudgeBlueprint(
            description="Rate the note",
            inputs={"note": "Text"},
            output="Rating",
            prompt="$note",
            question="How much?",
            levels=[JudgeRatingLevel(label=label) for label in labels],
        )

        assert question.levels[-1].label == labels[-1]
        assert blueprint.levels is not None

    def test_a_choice_of_many_options(self) -> None:
        values = [f"option {option_index}" for option_index in range(150_000)]

        assert parse_choices(raw=[{"value": value} for value in values]) == values

    def test_a_sequence_batching_many_times_over_one_path(self) -> None:
        taken_names = {"_bound_catalog_pages_3"}
        next_suffixes: dict[str, int] = {}
        names: list[str] = []
        for _ in range(30_000):
            name = make_private_binding_name(path="catalog.pages", taken_names=taken_names, next_suffixes=next_suffixes)
            taken_names.add(name)
            names.append(name)

        assert names[:4] == ["_bound_catalog_pages", "_bound_catalog_pages_2", "_bound_catalog_pages_4", "_bound_catalog_pages_5"]
        assert len(set(names)) == len(names)

    @pytest.mark.parametrize(
        "stylesheet",
        [
            pytest.param("url(" * 120_000, id="unclosed-urls"),
            pytest.param("url(" + " " * 500_000, id="an-unclosed-url-before-spaces"),
            pytest.param("url( " * 100_000, id="unclosed-urls-and-spaces"),
            pytest.param("/* " * 150_000, id="unclosed-comments"),
        ],
    )
    def test_a_long_stylesheet_naming_no_file(self, stylesheet: str) -> None:
        assert stylesheet_urls(stylesheet=stylesheet) == []
        assert stylesheet_urls(stylesheet=f"@import 'base.css'; a {{ b: url(band.png) }} {stylesheet}") == ["band.png", "base.css"]

    def test_a_long_template_of_unclosed_comments(self) -> None:
        assert literal_template_urls(template='<img src="logo.png">' + "{# " * 150_000) == ["logo.png"]

    def test_a_pattern_of_many_wide_ranges_ignoring_case(self) -> None:
        pattern = "(?i)^[" + "".join(f"{chr(0x100 + range_index)}-\uffff" for range_index in range(1300)) + "]+$"

        started = time.process_time()
        assert pattern_compile_error(pattern=pattern) is None
        # Compiling it with the case of every character looked up takes several seconds.
        assert time.process_time() - started < 1.0

    def test_many_redundant_inputs_beside_many_concepts(self) -> None:
        count = 4000
        concepts = "".join(f'Card{index} = {{ description = "A card", structure = {{ title = "Its title" }} }}\n' for index in range(count))
        pipes = "".join(
            f'[pipe.read_{index}]\ndescription = "Read"\noutput = "Text"\ninputs = {{ card = "Card{index}", "card.title" = "Text" }}\n'
            for index in range(count)
        )

        with pytest.raises(MthdsParserError) as exc_info:
            MthdsParser.make_pipelex_bundle_blueprint(mthds_content=f'domain = "cards"\n[concept]\n{concepts}{pipes}')

        redundant_errors = [error for error in exc_info.value.validation_errors if error.redundant_input_name is not None]
        assert len(redundant_errors) == count
        assert all(error.redundant_input_unwalkable_reason is None for error in redundant_errors)
