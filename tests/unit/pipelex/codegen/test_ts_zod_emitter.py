import random

import pytest

from pipelex.codegen.emitters.ts_zod import emit_ts_zod
from pipelex.codegen.resolved_concepts import ResolvedConcept, ResolvedLibrary, resolve_concepts_from_crate
from pipelex.core.concepts.concept_blueprint import ConceptBlueprint
from pipelex.core.concepts.concept_structure_blueprint import ConceptStructureBlueprint, ConceptStructureBlueprintFieldType
from pipelex.libraries.library_crate import LibraryCrate


def _crate_of_references(*, references: dict[str, list[str]]) -> LibraryCrate:
    """Concepts of a domain, each with one field for each concept it refers to."""
    return LibraryCrate(
        concepts={
            f"graph.{code}": ConceptBlueprint(
                description=code,
                structure={
                    f"to_{target.lower()}": ConceptStructureBlueprint(
                        description=target,
                        type=ConceptStructureBlueprintFieldType.CONCEPT,
                        concept_ref=f"graph.{target}",
                        required=True,
                    )
                    for target in targets
                }
                or {"label": ConceptStructureBlueprint(description="Label", type=ConceptStructureBlueprintFieldType.TEXT, required=True)},
            )
            for code, targets in references.items()
        }
    )


def _reaches_itself(*, code: str, references: dict[str, list[str]]) -> bool:
    reached: set[str] = set()
    pending = list(references[code])
    while pending:
        current = pending.pop()
        if current not in reached:
            reached.add(current)
            pending.extend(references[current])
    return code in reached


class TestTsZodEmitter:
    """Unit tests for the ts-zod pure types-file emitter.

    The `tsc --strict` compile gate on emitted TS lives in our cross-repo spec suite (D7);
    here we assert the structural contract of the pure types file.
    """

    def test_emits_a_pure_types_file_and_a_binder(self, pipeline_crate: LibraryCrate):
        files = emit_ts_zod(resolve_concepts_from_crate(pipeline_crate))
        assert [file.filename for file in files] == ["types.ts", "binder.ts"]
        content = files[0].content
        # types.ts is pure: imports only zod, nothing Pipelex.
        assert 'import { z } from "zod";' in content
        assert "pipelex" not in content
        assert "projection: types / ts-zod" in content

    def test_binder_validates_per_concept_over_the_types_file(self, pipeline_crate: LibraryCrate):
        binder = emit_ts_zod(resolve_concepts_from_crate(pipeline_crate))[1].content
        # The binder depends on the pure types file, not on zod directly.
        assert 'from "./types";' in binder
        assert "ReportSchema,\n  type Report," in binder
        # Keys are wire-native, so parse/serialize are a direct Schema.parse — no key remapping helper.
        assert "mapKeysDeep" not in binder
        assert "toCamel" not in binder
        assert "export function parseReport(wire: unknown): Report {" in binder
        assert "return ReportSchema.parse(wire);" in binder
        assert "export function serializeReport(value: Report): Report {" in binder

    def test_an_overlong_field_breaks_its_whole_member_chain(self, every_type_kind_crate: LibraryCrate):
        """Prettier breaks by call count, not by expression, so the break cannot be a `z.enum` special case.

        `z.string()` is the shortest expression the emitter produces, and a defaulted one still overflows on
        the authored field name and default literal alone. Left flat, a consumer's prettier run rewrites the
        bytes and `pipelex codegen check` reports an untouched artifact as hand-edited. Both shapes below are
        prettier 3.9.6's own output for the emitted crate.
        """
        content = emit_ts_zod(resolve_concepts_from_crate(every_type_kind_crate))[0].content

        assert '  default_summary_style: z\n    .string()\n    .default("a concise executive summary for the board"),' in content
        assert "  per_reviewer_summary_style_overrides: z\n    .record(z.string(), z.string())\n    .nullish()," in content
        # A single call has no chain to break: prettier explodes the enum members in place instead.
        assert '  workflow_state: z.enum([\n    "awaiting_triage",' in content

    def test_a_broken_chain_keeps_a_call_that_fits_on_its_own_line(self, every_type_kind_crate: LibraryCrate):
        """Prettier re-measures every call once the chain is broken, and one that now fits stays flat.

        The counterpart to the test above: `.default(…)` costs width on every defaulted field, so an
        ordinary four-choice enum reaches the break on nothing but that — and then sits far inside the
        print width at indent 4. Exploding its members anyway produces a shape prettier folds straight
        back, changing the artifact's bytes on the consumer's first format run. The threshold is exact:
        a call is left flat while `indent + len(call)` fits, and `fallback_state` above is the same
        shape past it.
        """
        content = emit_ts_zod(resolve_concepts_from_crate(every_type_kind_crate))[0].content

        assert '  escalation_severity: z\n    .enum(["low", "medium", "high", "critical"])\n    .default("medium"),' in content

    def test_an_exploded_choice_keeps_its_own_commas_and_brackets(self, every_type_kind_crate: LibraryCrate):
        """A choice is authored prose: split on what it holds, the emission stops being TypeScript.

        It may carry a comma, in a double-quoted choice and in one spelled single-quoted because it carries a `"`. The
        broken form is two *short* unterminated literals, so the print-width guard is blind to it. Its brackets need
        not balance either — `a)` is an ordinary answer option: the member-chain split counts brackets to find the
        depth-zero dots, so counting the ones *inside* a literal cuts the chain mid-literal.
        """
        content = emit_ts_zod(resolve_concepts_from_crate(every_type_kind_crate))[0].content

        assert '  escalation_reason: z.enum([\n    "blocked, awaiting the owner",\n    "stale, no movement for a week",' in content
        assert '  escalation_note: z.enum([\n    \'say "hi", then continue\',\n    "left unmarked",' in content

        assert '  survey_answer: z.enum([\n    "a) strongly agree with the proposal",\n' in content
        assert '    "b) agree. with some reservations",\n    "c unsure",\n  ]),' in content

    def test_a_quoted_choice_takes_the_quote_style_prettier_keeps(self, every_type_kind_crate: LibraryCrate):
        """Prettier normalizes a string literal to whichever quote needs fewer escapes, at any width.

        So the naive always-double spelling — double-quoted with both inner quotes escaped — is rewritten on
        the consumer's first format run and the artifact is reported as hand-edited. The rule reaches an
        object-literal *key* as well as a value: prettier quotes a non-identifier key in whichever style
        needs fewer escapes, so a dict default keyed `marked "urgent"` — legal TOML on a `type = "dict"`
        field — has to be emitted single-quoted too, next to the two spellings it is emitted beside. The dict
        default is authored in another order, so it also pins that the keys are sorted, whatever order they came in.
        """
        content = emit_ts_zod(resolve_concepts_from_crate(every_type_kind_crate))[0].content

        assert '  reviewer_verdict: z.enum([\'marked "urgent"\', "left unmarked"]),' in content
        assert '.default({ \'marked "urgent"\': 1, "per-reviewer": 3, total: 12 })' in content

    def test_temporal_defaults_emit_iso_wire_strings(self, temporal_defaults_crate: LibraryCrate):
        content = emit_ts_zod(resolve_concepts_from_crate(temporal_defaults_crate))[0].content
        assert 'starts_on: z.string().default("2026-07-11")' in content
        assert 'recorded_at: z.string().default("2026-07-11T09:30:00")' in content
        assert 'starts_at: z.string().default("09:30:00")' in content

    def test_explicitly_empty_structure_emits_an_empty_object_schema(self):
        crate = LibraryCrate(
            concepts={
                "demo.Marker": ConceptBlueprint(description="An empty marker", structure={}),
                "demo.Opaque": ConceptBlueprint(description="An opaque payload"),
            }
        )

        content = emit_ts_zod(resolve_concepts_from_crate(crate))[0].content

        assert "export const MarkerSchema = z.object({});" in content
        assert "export const OpaqueSchema = z.unknown();" in content

    def test_recursive_defaulted_field_declares_a_non_null_type(self):
        """A concept referring to itself declares its type, which `z.ZodType<Node>` is checked against, so it must be the
        schema's inferred output exactly: `.nullish()` infers `Node | null | undefined`, and a defaulted field infers `T`,
        with no `?` marker and no `null`.
        """
        crate = LibraryCrate(
            concepts={
                "graph.Node": ConceptBlueprint(
                    description="A recursive node",
                    structure={
                        "next": ConceptStructureBlueprint(
                            description="Next node",
                            type=ConceptStructureBlueprintFieldType.CONCEPT,
                            concept_ref="graph.Node",
                            required=False,
                        ),
                        "label": ConceptStructureBlueprint(description="A label", type=ConceptStructureBlueprintFieldType.TEXT, default_value="root"),
                        "depth": ConceptStructureBlueprint(description="How deep", type=ConceptStructureBlueprintFieldType.INTEGER, required=True),
                    },
                )
            }
        )

        content = emit_ts_zod(resolve_concepts_from_crate(crate))[0].content

        assert "export type Node = {\n  next?: Node | null;\n  label: string;\n  depth: number;\n};" in content
        assert "export const NodeSchema: z.ZodType<Node> = z.object({" in content
        assert "next: z.lazy(() => NodeSchema).nullish()" in content
        assert 'label: z.string().default("root")' in content
        assert "depth: z.number().int()," in content

    def test_mutually_recursive_concepts_use_explicit_types_and_annotated_schemas(self):
        crate = LibraryCrate(
            concepts={
                "graph.Left": ConceptBlueprint(
                    description="Left node",
                    structure={
                        "right": ConceptStructureBlueprint(
                            description="Right node",
                            type=ConceptStructureBlueprintFieldType.CONCEPT,
                            concept_ref="graph.Right",
                            required=True,
                        )
                    },
                ),
                "graph.Right": ConceptBlueprint(
                    description="Right node",
                    structure={
                        "left": ConceptStructureBlueprint(
                            description="Left node",
                            type=ConceptStructureBlueprintFieldType.CONCEPT,
                            concept_ref="graph.Left",
                            required=True,
                        )
                    },
                ),
            }
        )

        content = emit_ts_zod(resolve_concepts_from_crate(crate))[0].content

        assert "export type Left = {\n  right: Right;\n};" in content
        assert "export const LeftSchema: z.ZodType<Left> = z.object({" in content
        assert "export type Right = {\n  left: Left;\n};" in content
        assert "export const RightSchema: z.ZodType<Right> = z.object({" in content

    def test_the_concepts_given_explicit_types_are_those_that_reach_themselves(self) -> None:
        """Whatever the concepts refer to: a loop, a loop behind another one, or a chain that never comes back."""
        generator = random.Random(9)
        for _ in range(60):
            codes = [f"Note{letter}" for letter in "ABCDEFG"[: generator.randrange(1, 8)]]
            references = {code: generator.sample(codes, generator.randrange(min(len(codes), 3) + 1)) for code in codes}

            content = emit_ts_zod(resolve_concepts_from_crate(_crate_of_references(references=references)))[0].content

            explicitly_typed = {code for code in codes if f"export const {code}Schema: z.ZodType<{code}> =" in content}
            assert explicitly_typed == {code for code in codes if _reaches_itself(code=code, references=references)}, references

    def test_a_very_long_chain_of_concepts_is_emitted(self) -> None:
        codes = [f"Note{index}" for index in range(1200)]
        references = {code: [codes[index + 1]] if index + 1 < len(codes) else [] for index, code in enumerate(codes)}

        content = emit_ts_zod(resolve_concepts_from_crate(_crate_of_references(references=references)))[0].content

        assert "z.ZodType<" not in content

    def test_field_keys_are_wire_native_snake_case(self, edge_crate: LibraryCrate):
        # Keys are the crate's snake_case field names verbatim (D10) — the schema validates the wire
        # directly, with no camelCase remapping layer that could corrupt nested record/opaque data.
        content = emit_ts_zod(resolve_concepts_from_crate(edge_crate))[0].content
        assert "item_count: z.number().int()" in content
        assert "itemCount" not in content
        assert "@wire" not in content

    def test_collision_qualifies_type_names(self, edge_crate: LibraryCrate):
        content = emit_ts_zod(resolve_concepts_from_crate(edge_crate))[0].content
        assert "export const AlphaResultSchema = z.object({" in content
        assert "export const BetaResultSchema = z.object({" in content

    def test_collision_safe_names_are_shared_by_definitions_references_and_binders(self):
        concepts = [
            ResolvedConcept(
                concept_ref="foo.bar.Result",
                domain="foo.bar",
                code="Result",
                description="Hierarchical result",
                is_native=False,
                needs_qualification=True,
                base_ref="foo_bar.Result",
                fields=[],
                structureless=False,
                imprecision_reason=None,
                opaque_python_class=None,
            ),
            ResolvedConcept(
                concept_ref="foo_bar.Result",
                domain="foo_bar",
                code="Result",
                description="Underscored result",
                is_native=False,
                needs_qualification=True,
                base_ref=None,
                fields=[],
                structureless=True,
                imprecision_reason="concept declares no structure",
                opaque_python_class=None,
            ),
            ResolvedConcept(
                concept_ref="alpha.Result",
                domain="alpha",
                code="Result",
                description="Qualified result",
                is_native=False,
                needs_qualification=True,
                base_ref=None,
                fields=[],
                structureless=True,
                imprecision_reason="concept declares no structure",
                opaque_python_class=None,
            ),
            ResolvedConcept(
                concept_ref="other.AlphaResult",
                domain="other",
                code="AlphaResult",
                description="Bare alpha result",
                is_native=False,
                needs_qualification=False,
                base_ref=None,
                fields=[],
                structureless=True,
                imprecision_reason="concept declares no structure",
                opaque_python_class=None,
            ),
        ]
        forward = emit_ts_zod(ResolvedLibrary(mthds_version="0.1.0", concepts=concepts))
        reversed_output = emit_ts_zod(ResolvedLibrary(mthds_version="0.1.0", concepts=list(reversed(concepts))))

        assert forward == reversed_output
        types_content = forward[0].content
        binder_content = forward[1].content
        assert "export const FooBarResultSchema = z.lazy(() => FooBarResult2Schema);" in types_content
        assert types_content.count("export const FooBarResultSchema") == 1
        assert types_content.count("export const FooBarResult2Schema") == 1
        assert types_content.count("export const AlphaResultSchema") == 1
        assert types_content.count("export const AlphaResult2Schema") == 1
        assert binder_content.count("export function parseFooBarResult(") == 1
        assert binder_content.count("export function parseFooBarResult2(") == 1
        assert binder_content.count("export function parseAlphaResult(") == 1
        assert binder_content.count("export function parseAlphaResult2(") == 1

    @pytest.mark.parametrize("codes", [("Foo", "FooSchema"), ("FooSchema", "Foo")])
    def test_schema_derived_names_do_not_collide_with_authored_type_names(self, codes: tuple[str, str]):
        """`Foo` keeps `FooSchema` for its schema, and `FooSchema` is the one renamed, whichever concept comes first."""
        concepts = [
            ResolvedConcept(
                concept_ref=f"demo.{code}",
                domain="demo",
                code=code,
                description=f"{code} concept",
                is_native=False,
                needs_qualification=False,
                base_ref=None,
                fields=[],
                structureless=True,
                imprecision_reason="concept declares no structure",
                opaque_python_class=None,
            )
            for code in codes
        ]

        types_file, binder_file = emit_ts_zod(ResolvedLibrary(mthds_version="0.1.0", concepts=concepts))

        assert "export const FooSchema = z.unknown();" in types_file.content
        assert "export type FooSchema2 = z.infer<typeof FooSchema2Schema>;" in types_file.content
        assert "  FooSchema,\n  type Foo," in binder_file.content
        assert "  FooSchema2Schema,\n  type FooSchema2," in binder_file.content

    def test_dict_fields_render_records_honestly(self, materialized_image_crate: LibraryCrate):
        """The DICT path — an authored unspecified-values dict and an authored typed dict — renders
        honest z.record schemas with the imprecision surfaced, never a guessed shape; the pinned
        `Image` materializes flat pixel dimensions.
        """
        content = emit_ts_zod(resolve_concepts_from_crate(materialized_image_crate))[0].content
        assert "metadata: z.record(z.string(), z.unknown()).nullish()" in content
        assert "@imprecise dict value type unspecified" in content
        assert "captions: z.record(z.string(), z.string())" in content
        assert "width: z.number().int().nullish()" in content

    def test_imprecision_and_opaque_are_surfaced(self, edge_crate: LibraryCrate):
        content = emit_ts_zod(resolve_concepts_from_crate(edge_crate))[0].content
        # An untyped list is an honest z.unknown() item plus a JSDoc caveat, never a guessed shape.
        assert "items: z.array(z.unknown())" in content
        assert "@imprecise list item type unspecified" in content
        # A structureless / Python-backed concept is opaque unknown, surfaced.
        assert "export const BlobSchema = z.unknown();" in content
        assert "export const LegacySchema = z.unknown();" in content
