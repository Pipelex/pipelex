"""Unit tests for the narrowing relation — which schema changes shrink the values a file may carry.

The relation is tested on hand-built `PathFingerprint` records rather than on models, because what
is under test is the *comparison*, not the projection that feeds it. Two directions matter equally
and are asserted equally: a narrowing that goes unreported ships a change that breaks a user's boot
with a green gate behind it, and a widening reported as a narrowing is a gate crying wolf, which is
how a gate gets waved through and then ignored.
"""

import pytest

from pipelex.migration.fingerprint import ConstraintKind, PathFingerprint
from pipelex.migration.narrowing import describe_narrowing, lost_enumerated_spellings


def _record(
    *,
    value_type: str = "int",
    enum_members: list[str] | None = None,
    constraints: dict[ConstraintKind, int | float] | None = None,
    open_node: bool = False,
) -> PathFingerprint:
    return PathFingerprint(value_type=value_type, required=True, enum_members=enum_members, constraints=constraints, open_node=open_node)


class TestTheNarrowingRelation:
    @pytest.mark.parametrize(
        ("before_type", "after_type"),
        [
            ("int", "str"),
            ("str", "enum"),
            ("list[str]", "list[int]"),
            ("int | str", "int"),
            ("str", "table"),
        ],
    )
    def test_a_type_that_stops_accepting_what_it_accepted_is_a_narrowing(self, before_type: str, after_type: str) -> None:
        reasons = describe_narrowing(before=_record(value_type=before_type), after=_record(value_type=after_type))
        assert reasons == [f"its type went from '{before_type}' to '{after_type}'"]

    @pytest.mark.parametrize(
        ("before_type", "after_type"),
        [
            ("int", "int | str"),
            ("enum", "str"),
            ("literal", "str"),
            ("enum | literal", "str"),
            ("enum", "enum | int"),
        ],
    )
    def test_a_type_that_still_accepts_everything_it_did_is_not(self, before_type: str, after_type: str) -> None:
        """Both widening shapes: a union that gains members, and an enumerated type relaxed into `str`."""
        assert describe_narrowing(before=_record(value_type=before_type), after=_record(value_type=after_type)) == []

    @pytest.mark.parametrize(
        ("before_type", "after_type", "expected"),
        [
            ("str", "enum", []),
            ("enum | literal", "literal", []),
            ("int | literal", "literal", ["its type went from 'int | literal' to 'literal'"]),
            ("int | str", "enum", ["its type went from 'int | str' to 'enum'"]),
        ],
    )
    def test_under_a_remap_only_the_string_typed_members_are_exempt(self, before_type: str, after_type: str, expected: list[str]) -> None:
        """A remap rewrites string values, so it answers for a lost `str`, `enum` or `literal` member and
        for nothing else: a number the old type accepted and the new one does not is still a narrowing.
        """
        assert describe_narrowing(before=_record(value_type=before_type), after=_record(value_type=after_type), remapped=True) == expected

    @pytest.mark.parametrize(
        ("before_type", "after_type", "expected"),
        [
            ("dict[str, str]", "dict[str, enum | literal]", []),
            ("dict[str, list[str]]", "dict[str, list[int]]", []),
            ("dict[enum, str]", "dict[str, enum]", []),
            ("dict[str, str]", "dict[enum, str]", ["its type went from 'dict[str, str]' to 'dict[enum, str]'"]),
        ],
    )
    def test_an_open_mapping_leaves_its_values_to_their_own_record(self, before_type: str, after_type: str, expected: list[str]) -> None:
        """The values are compared on the mapping's `*` path, where an operation reaches them; its keys have no record but this one."""
        before = _record(value_type=before_type, open_node=True)
        after = _record(value_type=after_type, open_node=True)
        assert describe_narrowing(before=before, after=after) == expected

    def test_an_open_mapping_that_stops_being_one_is_a_narrowing(self) -> None:
        """The new type starts with the same mapping, so only its no longer being an open node tells the two apart."""
        before = _record(value_type="dict[str, str]", open_node=True)
        after = _record(value_type="dict[str, int] | list[str]")
        assert describe_narrowing(before=before, after=after) == ["its type went from 'dict[str, str]' to 'dict[str, int] | list[str]'"]

    def test_a_union_inside_a_container_is_one_member_not_two(self) -> None:
        """Splitting a rendered type on `|` without respecting brackets would read this as a widening."""
        reasons = describe_narrowing(before=_record(value_type="list[int | str]"), after=_record(value_type="int"))
        assert reasons == ["its type went from 'list[int | str]' to 'int'"]

    @pytest.mark.parametrize(
        ("before_type", "after_type"),
        [
            ("list[int]", "list[int | str]"),
            ("dict[str, int]", "dict[str, int | str]"),
            ("list[enum]", "list[str]"),
            ("dict[str, list[int]]", "dict[str, list[int | str]]"),
            ("int", "float"),
            ("list[int]", "list[float]"),
            ("enum", "literal"),
            ("literal", "enum"),
        ],
    )
    def test_a_container_or_scalar_that_only_gained_room_is_not_a_narrowing(self, before_type: str, after_type: str) -> None:
        """Four crying-wolf shapes, each a widening no file notices.

        A container whose item type widened is a widening of the container; `int` is accepted
        wherever `float` is, in strict validation as well as lax; and `enum` and `literal` are two
        renderings of the same thing — a closed set of string spellings — whose *member* movement
        is reported by the enumerated-spelling half rather than by the type half.
        """
        assert describe_narrowing(before=_record(value_type=before_type), after=_record(value_type=after_type)) == []

    @pytest.mark.parametrize(
        ("before_type", "after_type"),
        [
            ("list[int | str]", "list[int]"),
            ("dict[str, int]", "dict[str, str]"),
            ("float", "int"),
            ("list[int]", "list[int, str]"),
        ],
    )
    def test_a_container_whose_items_narrowed_is_still_a_narrowing(self, before_type: str, after_type: str) -> None:
        """The structural reading must not become a licence: same head, narrower argument, still red."""
        assert describe_narrowing(before=_record(value_type=before_type), after=_record(value_type=after_type)) == [
            f"its type went from '{before_type}' to '{after_type}'"
        ]

    @pytest.mark.parametrize(
        ("value_type", "before_constraints", "after_constraints"),
        [
            ("int", {ConstraintKind.GT: 0}, {ConstraintKind.GE: 1}),
            ("int", {ConstraintKind.GE: 1}, {ConstraintKind.GT: 0}),
            ("int", {ConstraintKind.LT: 10}, {ConstraintKind.LE: 9}),
            ("int | literal", {ConstraintKind.GT: 0}, {ConstraintKind.GE: 1}),
            # A fractional threshold names no integer of its own, so it is the same bound as the
            # whole number it rounds to — in both directions, and inclusive as well as exclusive.
            ("int", {ConstraintKind.GT: 1.5}, {ConstraintKind.GE: 2}),
            ("int", {ConstraintKind.GE: 2}, {ConstraintKind.GT: 1.5}),
            ("int", {ConstraintKind.GT: 0.5}, {ConstraintKind.GT: 0.9}),
            ("int", {ConstraintKind.GE: 0.5}, {ConstraintKind.GE: 1}),
            ("int", {ConstraintKind.LE: 10}, {ConstraintKind.LT: 10.5}),
            ("int", {ConstraintKind.LT: 10.5}, {ConstraintKind.LT: 10.1}),
            ("int", {ConstraintKind.LE: 9.5}, {ConstraintKind.LE: 9}),
            ("int", {ConstraintKind.GE: 0}, {ConstraintKind.GT: -0.5}),
        ],
    )
    def test_two_spellings_of_one_integer_bound_are_the_same_bound(
        self,
        value_type: str,
        before_constraints: dict[ConstraintKind, int | float],
        after_constraints: dict[ConstraintKind, int | float],
    ) -> None:
        """Over the integers `gt=0` and `ge=1` admit exactly the same values.

        Reading the swap as a tightening is a false breaking verdict on a schema nobody's file can
        tell apart, and the remedy the gate would name — bump the version, write an unsafe entry —
        is work with no beneficiary.
        """
        assert (
            describe_narrowing(
                before=_record(value_type=value_type, constraints=before_constraints),
                after=_record(value_type=value_type, constraints=after_constraints),
            )
            == []
        )

    def test_the_integer_reading_is_not_applied_to_a_float(self) -> None:
        """`gt=0` and `ge=1` are different bounds over the reals, and `0.5` is between them."""
        assert describe_narrowing(
            before=_record(value_type="float", constraints={ConstraintKind.GT: 0}),
            after=_record(value_type="float", constraints={ConstraintKind.GE: 1}),
        ) == ["its lower bound tightened from gt=0 to ge=1"]

    @pytest.mark.parametrize(
        ("before_constraints", "after_constraints", "expected_fragment"),
        [
            ({}, {ConstraintKind.GE: 1}, "its lower bound tightened from unbounded to ge=1"),
            ({ConstraintKind.GE: 1}, {ConstraintKind.GE: 5}, "its lower bound tightened from ge=1 to ge=5"),
            ({ConstraintKind.GE: 0}, {ConstraintKind.GT: 0}, "its lower bound tightened from ge=0 to gt=0"),
            ({ConstraintKind.LE: 10}, {ConstraintKind.LE: 6}, "its upper bound tightened from le=10 to le=6"),
            ({}, {ConstraintKind.MAX_LENGTH: 40}, "its maximum length tightened from unbounded to max_length=40"),
            ({ConstraintKind.MIN_LENGTH: 1}, {ConstraintKind.MIN_LENGTH: 3}, "its minimum length tightened from min_length=1 to min_length=3"),
            ({ConstraintKind.MULTIPLE_OF: 2}, {ConstraintKind.MULTIPLE_OF: 4}, "its step tightened from multiple_of=2 to multiple_of=4"),
            ({ConstraintKind.MULTIPLE_OF: 2}, {ConstraintKind.MULTIPLE_OF: 3}, "its step tightened from multiple_of=2 to multiple_of=3"),
        ],
    )
    def test_a_tightened_bound_is_a_narrowing(
        self,
        before_constraints: dict[ConstraintKind, int | float],
        after_constraints: dict[ConstraintKind, int | float],
        expected_fragment: str,
    ) -> None:
        reasons = describe_narrowing(before=_record(constraints=before_constraints), after=_record(constraints=after_constraints))
        assert reasons == [expected_fragment]

    @pytest.mark.parametrize(
        ("before_constraints", "after_constraints"),
        [
            ({ConstraintKind.GE: 5}, {ConstraintKind.GE: 1}),
            ({ConstraintKind.GE: 1}, {}),
            ({ConstraintKind.GT: 0}, {ConstraintKind.GE: 0}),
            ({ConstraintKind.LE: 6}, {ConstraintKind.LE: 10}),
            ({ConstraintKind.MAX_LENGTH: 40}, {}),
            ({ConstraintKind.MULTIPLE_OF: 4}, {ConstraintKind.MULTIPLE_OF: 2}),
            ({ConstraintKind.MULTIPLE_OF: 2}, {ConstraintKind.MULTIPLE_OF: 2}),
        ],
    )
    def test_a_relaxed_or_dropped_bound_is_not(
        self,
        before_constraints: dict[ConstraintKind, int | float],
        after_constraints: dict[ConstraintKind, int | float],
    ) -> None:
        """A bound that admits more values than it did asks for nothing: every old file survives it."""
        assert describe_narrowing(before=_record(constraints=before_constraints), after=_record(constraints=after_constraints)) == []

    def test_both_halves_are_reported_together(self) -> None:
        """One path can move both ways at once, and the author needs to read both reasons."""
        reasons = describe_narrowing(
            before=_record(value_type="int | str", constraints={ConstraintKind.LE: 10}),
            after=_record(value_type="int", constraints={ConstraintKind.LE: 6}),
        )
        assert reasons == ["its type went from 'int | str' to 'int'", "its upper bound tightened from le=10 to le=6"]

    def test_an_unchanged_record_narrows_nothing(self) -> None:
        record = _record(value_type="int", constraints={ConstraintKind.GE: 1, ConstraintKind.LE: 10})
        assert describe_narrowing(before=record, after=record) == []

    def test_a_spelling_the_new_member_set_lacks_is_lost(self) -> None:
        lost = lost_enumerated_spellings(
            before=_record(value_type="enum", enum_members=["basic", "premium"]),
            after=_record(value_type="enum", enum_members=["premium"]),
        )
        assert lost == ["basic"]

    def test_an_enum_relaxed_into_a_free_string_loses_no_spelling(self) -> None:
        """The set difference says every member vanished; the truth is that `str` accepts them all.

        Left as a raw difference, the most benign loosening a config model can undergo would demand
        a version bump and a remap for every spelling it had.
        """
        lost = lost_enumerated_spellings(
            before=_record(value_type="enum", enum_members=["basic", "premium"]),
            after=_record(value_type="str"),
        )
        assert lost == []

    def test_an_enumerated_container_relaxed_into_free_strings_loses_no_spelling(self) -> None:
        """The same relaxation one container down, which the type half already reads structurally.

        `list[enum]` to `list[str]` is the widening `test_a_container_or_scalar_that_only_gained_room_is_not_a_narrowing`
        asserts it is. Reading the exemption only at the top level made this half disagree with that
        one: no narrowing, and every spelling lost — a bump and an `unsafe` entry demanded, then
        reported to every user forever, for a change no file notices.
        """
        lost = lost_enumerated_spellings(
            before=_record(value_type="list[enum]", enum_members=["basic", "premium"]),
            after=_record(value_type="list[str]"),
        )
        assert lost == []

    def test_an_enumerated_container_relaxed_into_something_else_still_loses_its_spellings(self) -> None:
        """The exemption travels into the container, and so does its limit: `list[int]` accepts no spelling."""
        lost = lost_enumerated_spellings(
            before=_record(value_type="list[enum]", enum_members=["basic", "premium"]),
            after=_record(value_type="list[int]"),
        )
        assert lost == ["basic", "premium"]

    def test_an_enumerated_container_flattened_to_a_bare_string_still_loses_its_spellings(self) -> None:
        """A `list[enum]` is not absorbed by `str`: a file carrying a list stops validating outright."""
        lost = lost_enumerated_spellings(
            before=_record(value_type="list[enum]", enum_members=["basic", "premium"]),
            after=_record(value_type="str"),
        )
        assert lost == ["basic", "premium"]

    def test_an_enum_that_became_something_else_entirely_still_loses_its_spellings(self) -> None:
        """The exemption is for widening only — `int` accepts none of the spellings `str` did."""
        lost = lost_enumerated_spellings(
            before=_record(value_type="enum", enum_members=["basic", "premium"]),
            after=_record(value_type="int"),
        )
        assert lost == ["basic", "premium"]

    def test_a_literal_whose_spellings_became_non_strings_still_loses_them(self) -> None:
        """`Literal['a']` to `Literal[1]` renders the same type on both sides and records no members
        after — the one shape where the type comparison alone would wave a lost spelling through.
        """
        lost = lost_enumerated_spellings(
            before=_record(value_type="literal", enum_members=["a"]),
            after=_record(value_type="literal"),
        )
        assert lost == ["a"]

    @pytest.mark.parametrize(
        ("before_step", "after_step"),
        [(0.3, 0.1), (1.0, 0.5), (0.6, 0.2)],
    )
    def test_a_relaxed_float_step_is_read_exactly_rather_than_in_binary(self, before_step: float, after_step: float) -> None:
        """`0.3 % 0.1` is not zero in binary floating point; a widening must not read as a tightening for it."""
        reasons = describe_narrowing(
            before=_record(constraints={ConstraintKind.MULTIPLE_OF: before_step}),
            after=_record(constraints={ConstraintKind.MULTIPLE_OF: after_step}),
        )
        assert reasons == []
