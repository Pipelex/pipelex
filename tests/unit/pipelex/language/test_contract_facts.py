import re
import time
from typing import Annotated, Any

import pytest
import regex
from pydantic import create_model
from pytest_mock import MockerFixture

from pipelex.core.concepts.contract_fact_projection import ContractFacts
from pipelex.core.concepts.exceptions import ContractFactInvalidError
from pipelex.language import contract_facts
from pipelex.language.contract_facts import (
    _CACHE_MISS,  # pyright: ignore[reportPrivateUsage]
    _COMPILE_VERDICTS,  # pyright: ignore[reportPrivateUsage]
    _COMPILED_PATTERNS,  # pyright: ignore[reportPrivateUsage]
    MAX_PATTERN_EXPANDED_POSITIONS,
    MAX_PATTERN_SOURCE_CHARACTERS,
    PATTERN_SEARCH_TIMEOUT_SECONDS,
    ContractFactKey,
    ContractFactReason,
    FactSiteType,
    ValueClass,
    ValueFormat,
    _SizedCache,  # pyright: ignore[reportPrivateUsage]
    applicability_findings,
    constraint_break_message,
    contradiction_findings,
    format_sample,
    is_unit_identifier,
    malformed_fact_message,
    pattern_compile_error,
    pattern_expanded_positions,
    search_pattern,
    text_matches_format,
    value_findings,
)


class TestContractFacts:
    @pytest.mark.parametrize(
        ("unit", "known"),
        [("EUR", True), ("XYZ", True), ("percent", True), ("m", True), ("kg", True), ("eur", False), ("pounds", False), ("", False)],
    )
    def test_unit_identifiers(self, unit: str, known: bool) -> None:
        """A currency is three uppercase letters, known or not; the units of measure are a closed list."""
        assert is_unit_identifier(unit=unit) is known

    @pytest.mark.parametrize("text_format", list(ValueFormat))
    def test_every_format_sample_is_well_formed(self, text_format: ValueFormat) -> None:
        """The dry run's sample of a format satisfies that format, so a mock never breaks its own field."""
        assert text_matches_format(text=format_sample(text_format=text_format), text_format=text_format)

    @pytest.mark.parametrize(
        ("facts", "is_integer", "fact", "reason"),
        [
            ({"minimum": 5, "maximum": 1}, False, ContractFactKey.MAXIMUM, ContractFactReason.CONTRADICTORY),
            ({"minimum": 0, "exclusive_minimum": 0}, False, ContractFactKey.EXCLUSIVE_MINIMUM, ContractFactReason.CONTRADICTORY),
            ({"min_length": 10, "max_length": 5}, False, ContractFactKey.MIN_LENGTH, ContractFactReason.CONTRADICTORY),
            ({"exclusive_minimum": 2, "exclusive_maximum": 3}, True, ContractFactKey.EXCLUSIVE_MAXIMUM, ContractFactReason.CONTRADICTORY),
        ],
    )
    def test_contradictions(self, facts: dict[str, Any], is_integer: bool, fact: ContractFactKey, reason: ContractFactReason) -> None:
        findings = contradiction_findings(facts=facts, is_integer=is_integer)
        assert [(finding.fact, finding.reason) for finding in findings][:1] == [(fact, reason)]

    @pytest.mark.parametrize(
        ("facts", "value_class", "is_slot", "has_choices", "reason"),
        [
            ({"minimum": 1}, ValueClass.TEXT, False, False, ContractFactReason.INAPPLICABLE),
            ({"max_length": 3}, ValueClass.NUMBER, False, False, ContractFactReason.INAPPLICABLE),
            ({"max_length": 80}, None, True, False, ContractFactReason.NOT_VALUE_SLOT),
            ({"aggregate": "sum"}, ValueClass.NUMBER, True, False, ContractFactReason.INAPPLICABLE),
            ({"examples": ["x"]}, ValueClass.TEXT, True, True, ContractFactReason.INAPPLICABLE),
            ({}, ValueClass.NUMBER, True, True, ContractFactReason.INAPPLICABLE),
        ],
    )
    def test_applicability(
        self, facts: dict[str, Any], value_class: ValueClass | None, is_slot: bool, has_choices: bool, reason: ContractFactReason
    ) -> None:
        findings = applicability_findings(facts=facts, value_class=value_class, is_slot=is_slot, has_choices=has_choices)
        assert findings
        assert findings[0].reason == reason

    @pytest.mark.parametrize(
        ("value", "facts", "breaks"),
        [
            (9, {"maximum": 5}, "above the maximum"),
            (0, {"exclusive_minimum": 0}, "not above the exclusive minimum"),
            ("ab", {"min_length": 3}, "fewer than 3 characters"),
            ("order PO-123 sent", {"pattern": "PO-[0-9]{3}"}, None),
            ("PO-12", {"pattern": "^PO-[0-9]{3}$"}, "does not match the pattern"),
            ("nope", {"format": "email"}, "not well-formed as email"),
            (3, {"maximum": 5, "unit": "EUR"}, None),
        ],
    )
    def test_constraint_breaks(self, value: Any, facts: dict[str, Any], breaks: str | None) -> None:
        """A pattern is searched, as JSON Schema does, and a description never refuses a value."""
        message = constraint_break_message(value=value, facts=facts)
        if breaks is None:
            assert message is None
        else:
            assert message is not None
            assert breaks in message

    @pytest.mark.parametrize(
        ("facts", "site_type", "default_value", "fact"),
        [
            ({"minimum": 0, "maximum": 10}, FactSiteType.NUMBER, 20, ContractFactKey.MAXIMUM),
            ({"minimum": 0, "maximum": 10}, FactSiteType.NUMBER, -1, ContractFactKey.MINIMUM),
            ({"min_length": 1, "pattern": "^a"}, FactSiteType.TEXT, "bcd", ContractFactKey.PATTERN),
            ({"min_length": 4, "pattern": "^a"}, FactSiteType.TEXT, "abc", ContractFactKey.MIN_LENGTH),
            ({"max_length": 20, "format": "email"}, FactSiteType.TEXT, "nope", ContractFactKey.FORMAT),
        ],
    )
    def test_a_refused_default_names_the_constraint_it_breaks(
        self, facts: dict[str, Any], site_type: FactSiteType, default_value: Any, fact: ContractFactKey
    ) -> None:
        """The fact named is the one the default breaks, never merely the first constraint declared."""
        findings = value_findings(facts=facts, site_type=site_type, default_value=default_value)
        assert [(finding.fact, finding.reason) for finding in findings] == [(fact, ContractFactReason.VALUE_BREAKS_CONTRACT)]

    def test_a_catastrophic_pattern_is_stopped_and_refuses_the_value(self, mocker: MockerFixture) -> None:
        """A pattern that backtracks without bound is searched with a time limit, which the engine is given and stops at:
        the value is refused, never let through.
        """
        pattern = "^(a|aa)+$"
        engine = mocker.Mock(wraps=regex.compile(pattern))
        mocker.patch.object(contract_facts, "_compiled_pattern", return_value=engine)
        message = constraint_break_message(value="a" * 40 + "!", facts={"pattern": pattern})
        assert message is not None
        assert f"the search passed its time limit of {PATTERN_SEARCH_TIMEOUT_SECONDS} s" in message
        # A search the engine stops early is made again for the time left, so the first limit given is the longest.
        assert max(call.kwargs["timeout"] for call in engine.search.call_args_list) == PATTERN_SEARCH_TIMEOUT_SECONDS

    def test_a_pattern_overrunning_on_its_own_example_is_refused_as_malformed(self) -> None:
        """An example the pattern cannot be searched in within the limit refuses the pattern, the fact to rewrite."""
        findings = value_findings(facts={"pattern": "^(a|aa)+$", "examples": ["a" * 40 + "!"]}, site_type=FactSiteType.TEXT)
        assert [(finding.fact, finding.reason) for finding in findings] == [(ContractFactKey.PATTERN, ContractFactReason.MALFORMED)]

    @pytest.mark.parametrize(
        ("pattern", "positions"),
        [
            ("^PO-[0-9]{6}$", 35),
            ("[a-z]", 5),
            ("[A-Za-z0-9+/]{700}", 9100),
            ("(?:ab){50}", 100),
            ("((a{10}){10}){10}", 1000),
            ("x{0,1000000}", 1),
            (r"\{5000}", 6),
            ("(?x)(ab){ 100}", 200),
            ("(?x)(ab){100 }", 200),
            ("(?x)(ab){ 100 , }", 200),
            ("(?x)a{1 0}", 10),
            ("(?x)(ab) {3}", 6),
            ("(?x)(a{10})  # ten letters\n{10}", 100),
            ("(?x:(ab){ 50})", 100),
            ("(?ix)(ab){ 50}", 100),
            ("(?x)(?-x:a {3})", 4),
            ("(?x)[ ]{3}", 9),
            ("(ab){ 100}", 8),
            ("(?x)(ab){#ten\n100}", 200),
            ("(?x)(ab){100#ten\n}", 200),
            ("(?x)(ab){1#ten\n00}", 200),
            ("(?x)(ab){#a } inside a comment\n100}", 200),
            ("(?x)(ab){#no line end", 3),
            ("(?x)a{ b 50}", 6),
            ("^(ab)(?#c){3}$", 8),
            ("a(?#x)(?#y){3}", 3),
            ("a(?#x\\)y){2}", 2),
            ("(?x)a (?#c) {3}", 3),
            ("[[:alpha:]]{3}", 33),
            ("[x[:digit:]y]", 13),
            ("[^[:alpha:]](b){3}", 15),
            ("[[:alpha:]a{3}]", 15),
            ("[[:alpha]a{3}:]]", 15),
            ("(x)(?(1)ab){3}", 7),
            ("(x)(?(1)a{3})", 4),
            ("(?P<n>x)(?(n)ab|c){2}", 9),
            ("(?x)" + ("a{" + " " * 20) * 170 + "}", 341),
            ("(?:ab){e<=0}{3}", 6),
            ("(?:ab){e<1}{3}", 6),
            ("(?:ab){0<=e<=0}{3}", 6),
            ("(?:ab){i<=0,d<=0,s<=0}{3}", 6),
            ("(?:ab){e<=0,2i+1d<=3}{3}", 6),
            ("(?:ab){e<=0:[a-z}]}{3}", 6),
            (r"(?:ab){e<=0:\N{DIGIT ONE}}{3}", 6),
            ("(?:ab){e<=0}{e<=0}{3}", 6),
            ("(?x)(?:ab){ e <= 0 #none\n}{3}", 6),
            ("(?:ab){x<=0}{3}", 10),
            ("(?:ab){i<=0}{3}", 10),
            ("(?:ab){e<=0,e<=0}{3}", 15),
            ("a{\u0663}{3}", 6),
            ("(?:(?:()){4}){3}", 12),
            ("(){3}", 3),
            ("(?:()(?:)(?=)){3}", 9),
            ("(?i)a(?i){3}", 3),
        ],
    )
    def test_expanded_positions(self, pattern: str, positions: int) -> None:
        """Counted repetitions are written out at their lower counts, nested ones multiplied; a group prefix holds none."""
        assert pattern_expanded_positions(pattern=pattern) == positions

    @pytest.mark.parametrize(
        "pattern",
        [
            "a{100000000}",
            "(ab){1000000}",
            "((a{100}){100}){2}",
            "(?x)(ab){ 100000}",
            "(?x)(ab){100000 }",
            "(?x:(ab){ 100000})",
            "(?ix)(ab){ 100000}",
            "(?x)(a{100})\n{1000}",
            "(?x)(a{100}# a comment )\n){1000}",
            "(?x)(ab){#c\n100000}",
            "(?x)(ab){100000#c\n}",
            "(?x)(ab){ 100000 , #c\n}",
            "[A-Za-z0-9+/]{4000}",
            "[a-z]{2001}",
            "^(ab)(?#c){100000}$",
            "[a-z](?#){100000}",
            "[[:alpha:](?#](a{20000})",
            "(?x)[[:alpha:]#](a{20000})",
            "(x)(?(1)(?:a{1000})){5000}",
            "(?:(?:ab){e<=0}{200}){e<=0}{200}",
            "(?x)(?:(?:ab){ e < 1 }{200}){200}",
            "(?:(?:ab){i<=0,d<=0,s<=0:[a-z]}{200}){200}",
            "a{\u0663}{20000}",
            "(?:(){200}){200}",
            "(?:" + "()" * 100 + "){200}",
            "(?!){20000}",
        ],
    )
    def test_a_pattern_writing_out_past_the_bound_is_malformed(self, pattern: str) -> None:
        """A pattern whose counted repetitions write out past the bound is refused before the search engine compiles it,
        which would hold memory and time in proportion to the counts.
        """
        started = time.perf_counter()
        message = malformed_fact_message(key=ContractFactKey.PATTERN, value=pattern)
        assert time.perf_counter() - started < 1.0
        assert message is not None
        assert str(MAX_PATTERN_EXPANDED_POSITIONS) in message

    def test_a_pattern_at_the_source_bound_is_judged_as_usual(self) -> None:
        """A pattern written with exactly the most characters a pattern may hold compiles like any other."""
        pattern = "^" + "a" * (MAX_PATTERN_SOURCE_CHARACTERS - 2) + "$"
        assert len(pattern) == MAX_PATTERN_SOURCE_CHARACTERS
        assert malformed_fact_message(key=ContractFactKey.PATTERN, value=pattern) is None

    def test_a_pattern_past_the_source_bound_is_malformed_and_never_compiled(self) -> None:
        """A pattern one character longer than the bound is refused, naming the bound, before either engine reads it, and
        neither the kept verdicts nor the kept compiled patterns hold it afterwards.
        """
        _COMPILE_VERDICTS.clear()  # pyright: ignore[reportPrivateUsage]
        _COMPILED_PATTERNS.clear()  # pyright: ignore[reportPrivateUsage]
        regex_module_cache: dict[Any, Any] = getattr(regex, "_cache", None) or getattr(getattr(regex, "_main", None), "_cache", {})
        regex_cache_size = len(regex_module_cache)
        pattern = "[" + "a" * (MAX_PATTERN_SOURCE_CHARACTERS - 1) + "]"
        assert len(pattern) == MAX_PATTERN_SOURCE_CHARACTERS + 1
        message = malformed_fact_message(key=ContractFactKey.PATTERN, value=pattern)
        assert message is not None
        assert str(MAX_PATTERN_SOURCE_CHARACTERS) in message
        assert len(_COMPILE_VERDICTS) == 0  # pyright: ignore[reportPrivateUsage]
        assert len(_COMPILED_PATTERNS) == 0  # pyright: ignore[reportPrivateUsage]
        assert len(regex_module_cache) == regex_cache_size

    @pytest.mark.parametrize("pattern", ["^[a-z]{2001}$", "^" + "a" * 4097 + "$"], ids=["counted_positions", "source_length"])
    def test_a_class_built_with_a_malformed_pattern_is_refused(self, pattern: str) -> None:
        """A field whose pattern the language refuses as malformed refuses its class when it is built, as its method's
        load would, rather than leaving the field unchecked.
        """
        with pytest.raises(ContractFactInvalidError) as exc_info:
            create_model("Probe", code=(Annotated[str, ContractFacts({"pattern": pattern})], ...))
        assert exc_info.value.fact == ContractFactKey.PATTERN
        assert exc_info.value.reason == ContractFactReason.MALFORMED

    @pytest.mark.parametrize(
        "pattern",
        [
            "(?<=[a-z])x",
            "(?<=[a-z]+)x",
            "(?<![A-Z]|[0-9]{2})x",
            "(?i)(?<=[a-z]{2})[^a-z]",
            "(?P<year>[0-9]{4})(?P<year>[0-9]{2})",
            "[z-a]",
            "[a-z",
            "([0-9])(?(1)[a-z]|[A-Z])",
            "(?>[a-z]+)[0-9]++",
            "(?s:[a-z].)(?x: [a-z] # letters\n)",
        ],
    )
    def test_a_pattern_is_judged_as_the_standard_library_compiles_it(self, pattern: str) -> None:
        """The refusal Python's `re` words, about a character class or what surrounds one, is the one given."""
        expected: str | None = None
        try:
            re.compile(pattern)
        except re.error as exc:
            expected = str(exc)
        message = pattern_compile_error(pattern=pattern)
        assert (message is None) == (expected is None)
        assert expected is None or expected in str(message)

    def test_a_kept_pattern_counts_its_source_text_against_the_cache_bound(self) -> None:
        """A pattern kept for the next search counts its own text, a long comment included, not only its compiled form."""
        _COMPILED_PATTERNS.clear()  # pyright: ignore[reportPrivateUsage]
        pattern = "(?x)a#" + "c" * 4000
        assert search_pattern(text="a", pattern=pattern) is True
        assert _COMPILED_PATTERNS.size > len(pattern)  # pyright: ignore[reportPrivateUsage]

    def test_judging_and_searching_a_pattern_keep_its_compiled_form_in_bounded_caches_only(self) -> None:
        """A pattern judged and searched is compiled outside the engines' own caches, and the compiled form kept for the
        next search counts against a bound on the bytes the kept patterns hold.
        """
        regex_module_cache: dict[Any, Any] = getattr(regex, "_cache", None) or getattr(getattr(regex, "_main", None), "_cache", {})
        regex_cache_size = len(regex_module_cache)
        _COMPILE_VERDICTS.clear()  # pyright: ignore[reportPrivateUsage]
        _COMPILED_PATTERNS.clear()  # pyright: ignore[reportPrivateUsage]
        pattern = "^ORDER-[0-9]{4}-[a-z]{3}-kept-in-bounded-caches$"
        assert pattern_compile_error(pattern=pattern) is None
        assert search_pattern(text="ORDER-2026-abc-kept-in-bounded-caches", pattern=pattern) is True
        assert len(regex_module_cache) == regex_cache_size
        standard_library_cache_keys = [*getattr(re, "_cache", {}), *getattr(re, "_cache2", {})]
        assert not any(pattern in key for key in standard_library_cache_keys if isinstance(key, tuple))
        assert _COMPILE_VERDICTS.get(key=pattern) is not _CACHE_MISS  # pyright: ignore[reportPrivateUsage]
        assert _COMPILED_PATTERNS.get(key=pattern) is not _CACHE_MISS  # pyright: ignore[reportPrivateUsage]

    def test_a_sized_cache_drops_its_least_recently_used_entries_past_either_bound(self) -> None:
        """Past its number of entries or its total size, the cache drops what was used least recently, and never keeps an
        entry larger than its whole size.
        """
        cache: _SizedCache[int] = _SizedCache(max_entries=3, max_size=10)  # pyright: ignore[reportPrivateUsage]
        cache.put(key="a", value=1, size=4)
        cache.put(key="b", value=2, size=4)
        assert cache.get(key="a") == 1
        cache.put(key="c", value=3, size=4)
        assert [cache.get(key=key) == value for key, value in (("a", 1), ("b", 2), ("c", 3))] == [True, False, True]
        assert cache.size == 8
        cache.put(key="d", value=4, size=11)
        assert cache.get(key="d") is _CACHE_MISS  # pyright: ignore[reportPrivateUsage]
        cache.put(key="e", value=5, size=1)
        cache.put(key="f", value=6, size=1)
        assert len(cache) == 3
        assert cache.get(key="a") is _CACHE_MISS  # pyright: ignore[reportPrivateUsage]

    @pytest.mark.parametrize(
        ("value", "facts"),
        [
            ("x" * 100_000, {"max_length": 3}),
            ("x" * 100_000, {"pattern": "^y"}),
            # No constraint: the long value is judged as an `examples` fact that is not an array.
            ("x" * 100_000, {}),
        ],
    )
    def test_a_refusal_quotes_a_long_value_cut_short(self, value: Any, facts: dict[str, Any]) -> None:
        """A refusal never carries a whole long value, which may be a stored text a caller would not see logged."""
        message = constraint_break_message(value=value, facts=facts) or malformed_fact_message(key=ContractFactKey.EXAMPLES, value=value)
        assert message is not None
        assert len(message) < 300
