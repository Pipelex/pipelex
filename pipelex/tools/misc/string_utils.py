import heapq
import re
from collections.abc import Iterable, Mapping


def has_text(text: str) -> bool:
    """Checks if a string contains any alphanumeric characters.

    This function uses a regex pattern to check for the presence of any alphanumeric
    character, including non-ASCII characters (e.g., é, ñ, etc.).

    Args:
        text (str): The string to check for alphanumeric content.

    Returns:
        bool: True if the string contains at least one alphanumeric character, False otherwise.

    """
    return bool(re.search(r"\w", text))


def is_numeric_string(text: str) -> bool:
    """Checks if a string is purely a number, in any of the forms ``float()`` accepts.

    Broader than ``str.isdigit()``: it also catches the signed, decimal and exponent forms
    (``-86400``, ``86400.0``, ``8.64e4``).

    Args:
        text (str): The string to check.

    Returns:
        bool: True if the string holds nothing but a number, False otherwise.

    """
    try:
        float(text.strip())
    except ValueError:
        return False
    return True


def is_none_or_has_text(text: str | None) -> bool:
    """Checks if a string is None or contains alphanumeric characters.

    This function combines a None check with the has_text function to validate that
    a string is either None or contains meaningful content.

    Args:
        text (str | None): The string to check, which can be None.

    Returns:
        bool: True if the string is None or contains at least one alphanumeric character,
              False if it's an empty string or contains only non-alphanumeric characters.

    """
    return text is None or has_text(text)


def is_not_none_and_has_text(text: str | None) -> bool:
    """Checks if a string is not None and contains alphanumeric characters.

    This function combines a None check with the has_text function to validate that
    a string exists and contains meaningful content. It's the opposite of is_none_or_has_text.

    Args:
        text (str | None): The string to check, which can be None.

    Returns:
        bool: True if the string is not None and contains at least one alphanumeric character,
              False if it's None, empty, or contains only non-alphanumeric characters.

    """
    return text is not None and has_text(text)


def camel_to_snake_case(name: str) -> str:
    """Converts a camelCase string to snake_case format.

    This function identifies word boundaries in camelCase by looking for transitions
    between lowercase and uppercase letters, then joins the words with underscores.

    Args:
        name (str): The camelCase string to convert (e.g., "myVariableName").

    Returns:
        str: The snake_case version of the string (e.g., "my_variable_name").

    Example:
        >>> camel_to_snake_case("thisIsATest")
        'this_is_a_test'

    """
    s1 = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", name)
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s1).lower()


def pascal_case_to_snake_case(name: str) -> str:
    """Converts a PascalCase string to snake_case format.

    This function is a wrapper around camel_to_snake_case, as the same conversion
    rules apply to both PascalCase and camelCase strings.

    Args:
        name (str): The PascalCase string to convert (e.g., "MyVariableName").

    Returns:
        str: The snake_case version of the string (e.g., "my_variable_name").

    Example:
        >>> pascal_case_to_snake_case("ThisIsATest")
        'this_is_a_test'

    """
    return camel_to_snake_case(name=name)


def pascal_case_to_kebab(name: str) -> str:
    """Converts a PascalCase string to kebab-case format.

    Acronym-aware: groups of uppercase letters stay together when followed by
    another acronym character (``HTTPError`` -> ``http-error``,
    ``V2APIError`` -> ``v2-api-error``), and a single uppercase introducer in
    front of a CamelCase tail also breaks (``OAuth2`` -> ``o-auth2``).

    Splits on the two transitions that mark a word boundary in PascalCase:
    ``[a-z0-9] -> [A-Z]`` (lowercase/digit followed by uppercase) and
    ``[A-Z] -> [A-Z][a-z]`` (uppercase followed by uppercase + lowercase).

    Args:
        name (str): The PascalCase string to convert (e.g., "MyVariableName" or "APIError").

    Returns:
        str: The kebab-case version of the string (e.g., "my-variable-name" or "api-error").

    Examples:
        >>> pascal_case_to_kebab("FooBarBaz")
        'foo-bar-baz'
        >>> pascal_case_to_kebab("APIError")
        'api-error'
        >>> pascal_case_to_kebab("HTTPError")
        'http-error'
        >>> pascal_case_to_kebab("EnvVarNotFound")
        'env-var-not-found'
        >>> pascal_case_to_kebab("OAuth2")
        'o-auth2'
        >>> pascal_case_to_kebab("V2APIError")
        'v2-api-error'

    """
    parts = re.split(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", name)
    return "-".join(part.lower() for part in parts if part)


def pascal_case_to_sentence(name: str) -> str:
    """Converts a PascalCase string to a capitalized sentence.

    This function splits a PascalCase string at word boundaries and spaces.
    - Preserves fully uppercase words (e.g., "BOB", "JSON")
    - Converts PascalCase components to lowercase (e.g., "LowKey" -> "low key")

    Args:
        name (str): The string to convert (e.g., "ThisIsATest" or "BOB LowKey").

    Returns:
        str: The formatted string with preserved uppercase words (e.g., "BOB low key").

    Example:
        >>> pascal_case_to_sentence("HelloWorld")
        'Hello world'
        >>> pascal_case_to_sentence("BOB LowKey")
        'BOB low key'
        >>> pascal_case_to_sentence("ParseJSONData")
        'Parse JSON data'

    """
    # First split by spaces
    space_parts: list[str] = name.split()
    result_parts: list[str] = []

    for part in space_parts:
        if part.isupper():
            # Preserve fully uppercase words
            result_parts.append(part)
        else:
            # Handle PascalCase parts
            words: list[str] = re.findall(r"([A-Z][a-z]+|[A-Z]{2,}(?=[A-Z][a-z]|\d|\W|$)|[A-Z]{2,}|[0-9]+)", part)
            processed_words: list[str] = [word if word.isupper() else word.lower() for word in words]
            result_parts.append(" ".join(processed_words))

    # Capitalize only the leading character so preserved uppercase acronyms (e.g. "JSON") survive.
    joined = " ".join(result_parts)
    return joined[:1].upper() + joined[1:] if joined else joined


def snake_to_pascal_case(snake_str: str) -> str:
    """Converts a snake_case string to PascalCase format.

    This function splits the string at underscores, capitalizes the first letter
    of each component, and joins them together without separators.

    Args:
        snake_str (str): The snake_case string to convert (e.g., "my_variable_name").

    Returns:
        str: The PascalCase version of the string (e.g., "MyVariableName").

    Example:
        >>> snake_to_pascal_case("hello_world")
        'HelloWorld'

    """
    components = snake_str.split("_")
    return "".join(component.title() for component in components)


def snake_to_capitalize_first_letter(snake_str: str) -> str:
    """Converts a snake_case string to a space-separated string with the first letter capitalized.

    This function splits the string at underscores, joins the components with spaces,
    and capitalizes only the first letter of the entire string.

    Args:
        snake_str (str): The snake_case string to convert (e.g., "hello_world").

    Returns:
        str: The space-separated string with first letter capitalized (e.g., "Hello world").

    Example:
        >>> snake_to_capitalize_first_letter("this_is_a_test")
        'This is a test'

    """
    components = snake_str.split("_")
    phrase = " ".join(components)
    return phrase.capitalize()


def snake_to_title_case(snake_str: str) -> str:
    """Converts a snake_case string to Title Case with spaces.

    This function splits the string at underscores, joins the components with spaces,
    and capitalizes the first letter of each word.

    Args:
        snake_str (str): The snake_case string to convert (e.g., "hello_world").

    Returns:
        str: The Title Case string with spaces (e.g., "Hello World").

    Example:
        >>> snake_to_title_case("cv_matching_graph")
        'Cv Matching Graph'

    """
    return snake_str.replace("_", " ").title()


# The two identifier grammars of MTHDS, written once as unanchored regex fragments that every anchored
# pattern is composed from, so the grammars of pipe codes, input names, a binding step's `result` and the
# segments of a field path cannot drift apart:
# - a snake_case identifier, the grammar of a pipe code, of a domain segment and of an input name;
# - a field-path segment, the grammar of each segment of a path a binding step reads: a letter, then
#   letters, digits and underscores, so a segment never starts with the underscore that marks a private name.
SNAKE_CASE_IDENTIFIER_REGEX = r"[a-z][a-z0-9_]*"
FIELD_PATH_SEGMENT_REGEX = r"[A-Za-z][A-Za-z0-9_]*"

# The anchored forms, as a JSON Schema `pattern` writes them.
SNAKE_CASE_PATTERN = rf"^{SNAKE_CASE_IDENTIFIER_REGEX}$"
FIELD_PATH_PATTERN = rf"^{FIELD_PATH_SEGMENT_REGEX}(?:\.{FIELD_PATH_SEGMENT_REGEX})*$"


def is_snake_case(word: str) -> bool:
    return re.fullmatch(SNAKE_CASE_IDENTIFIER_REGEX, word) is not None


def is_field_path(*, path: str) -> bool:
    """Whether a string is a field path: segments matching ``FIELD_PATH_SEGMENT_REGEX``, separated by single dots."""
    return re.fullmatch(FIELD_PATH_PATTERN, path) is not None


def is_pascal_case(word: str) -> bool:
    return re.fullmatch(r"[A-Z][a-zA-Z0-9]*", word) is not None


def get_root_from_dotted_path(dotted_path: str) -> str:
    """Extract the root segment from a dot-separated path.

    This function returns the first segment of a dotted path (everything before
    the first dot). If there is no dot, returns the entire string unchanged.

    Args:
        dotted_path: A string that may contain dots as separators (e.g., "object.attribute.sub").

    Returns:
        The first segment before the first dot, or the whole string if no dot exists.

    Examples:
        >>> get_root_from_dotted_path("foo.bar.baz")
        'foo'
        >>> get_root_from_dotted_path("foo.bar")
        'foo'
        >>> get_root_from_dotted_path("foo")
        'foo'
        >>> get_root_from_dotted_path("")
        ''

    """
    return dotted_path.split(".", 1)[0]


def find_private_path_segment(*, path: str) -> str | None:
    """Return the first segment of a dotted path that starts with an underscore, or None.

    A method author writes dotted paths (a construct field's `from`, a batch's list, an image reference)
    that the runtime walks with `getattr`. A segment starting with an underscore is how such a walk
    reaches Python internals (`__class__.__init__.__globals__`), so every such walk refuses one.

    Examples:
        >>> find_private_path_segment(path="deal.customer_name") is None
        True
        >>> find_private_path_segment(path="note.__class__.__init__")
        '__class__'
    """
    return next((segment for segment in path.split(".") if segment.startswith("_")), None)


def pluralize(*, count: int, singular: str, plural: str | None = None) -> str:
    """Pick the singular or plural form of a word based on a count.

    Returns ``singular`` when ``count == 1``, otherwise ``plural`` (defaulting to
    ``singular`` + "s"). Works for nouns ("pipe"/"pipes") and verbs ("is"/"are").

    Args:
        count: The quantity that drives the agreement.
        singular: The form to use when ``count == 1``.
        plural: The form to use otherwise; defaults to ``singular`` + "s" for
            regular nouns. Pass it for irregular plurals or verbs.

    Returns:
        The grammatically-agreed form of the word.

    Examples:
        >>> pluralize(count=1, singular="pipe")
        'pipe'
        >>> pluralize(count=2, singular="pipe")
        'pipes'
        >>> pluralize(count=0, singular="pipe")
        'pipes'
        >>> pluralize(count=1, singular="is", plural="are")
        'is'
        >>> pluralize(count=3, singular="entry", plural="entries")
        'entries'

    """
    if count == 1:
        return singular
    return plural or f"{singular}s"


def count_with_noun(*, count: int, singular: str, plural: str | None = None) -> str:
    """Format a count together with its grammatically-agreed noun.

    Produces "1 pipe" / "2 pipes" so messages stay clean instead of resorting to
    the "(s)" shorthand. Delegates the noun agreement to :func:`pluralize`.

    Args:
        count: The quantity to render and to drive the noun's agreement.
        singular: The singular form of the noun.
        plural: The plural form; defaults to ``singular`` + "s".

    Returns:
        The count followed by a space and the agreed noun form.

    Examples:
        >>> count_with_noun(count=1, singular="pipe")
        '1 pipe'
        >>> count_with_noun(count=2, singular="pipe")
        '2 pipes'
        >>> count_with_noun(count=0, singular="entry", plural="entries")
        '0 entries'

    """
    return f"{count} {pluralize(count=count, singular=singular, plural=plural)}"


def matches_wildcard_pattern(text: str, *, pattern: str) -> bool:
    """Check if a text matches a wildcard pattern.

    Supports wildcards (*) at the beginning, end, or both.
    A single asterisk (*) matches any text.

    Args:
        text: The text to check against the pattern
        pattern: The pattern to match against, supporting wildcards (*)

    Returns:
        True if the text matches the pattern

    Examples:
        >>> matches_wildcard_pattern("claude-3-sonnet", pattern="claude-*")
        True
        >>> matches_wildcard_pattern("gpt-4o-mini", pattern="*mini")
        True
        >>> matches_wildcard_pattern("mistral-large", pattern="*large*")
        True
        >>> matches_wildcard_pattern("any-model", pattern="*")
        True
        >>> matches_wildcard_pattern("exact-match", pattern="exact-match")
        True

    """
    if pattern == "*":
        return True
    elif pattern.startswith("*") and pattern.endswith("*"):
        # Pattern like "*sonnet*"
        middle = pattern[1:-1]
        return middle in text
    elif pattern.startswith("*"):
        # Pattern like "*sonnet"
        suffix = pattern[1:]
        return text.endswith(suffix)
    elif pattern.endswith("*"):
        # Pattern like "claude-*"
        prefix = pattern[:-1]
        return text.startswith(prefix)
    else:
        # Exact match
        return text == pattern


#: The most characters two names may hold together for `close_matches` to compare them as difflib does, which takes longer
#: than reading them.
_DIFFLIB_COMPARED_CHARACTERS = 400


def _common_prefix_length(*, first: str, second: str) -> int:
    """How many characters two texts both start with, found by comparing slices, which reads each text a few times at most."""
    shared_length = 0
    unshared_length = min(len(first), len(second)) + 1
    while unshared_length - shared_length > 1:
        middle = (shared_length + unshared_length) // 2
        if first[shared_length:middle] == second[shared_length:middle]:
            shared_length = middle
        else:
            unshared_length = middle
    return shared_length


def _common_ends_length(*, first: str, second: str) -> int:
    """How many characters two texts share at their start and, past those, at their end."""
    start_length = _common_prefix_length(first=first, second=second)
    return start_length + _common_prefix_length(first=first[start_length:][::-1], second=second[start_length:][::-1])


def _longest_common_subsequence_length(*, character_positions: dict[str, int], name_length: int, candidate: str) -> int:
    """The length of the longest common subsequence of a name and a candidate, in one step per character of the candidate.

    `character_positions` holds, by character of the name, the positions where it stands, as the bits of an integer. Each
    step updates the whole row of the usual dynamic programme at once, as the bits of `row` (Hyyrö's algorithm).
    """
    full_row = (1 << name_length) - 1
    row = full_row
    for character in candidate:
        matched = row & character_positions.get(character, 0)
        row = ((row + matched) | (row - matched)) & full_row
    return name_length - row.bit_count()


class _DifflibScorer:
    """Scores candidates against one name as `difflib.SequenceMatcher(b=name).ratio()` does, many times faster.

    difflib takes the longest run of characters the two names share, the first one of that length, then does the same on
    each side of it. It finds a run by going through every place of the name that holds each character of the candidate.
    Here the places of the name where a run of characters starts are the bits of an integer, looked up by the run itself.
    """

    # As difflib does, a character found this often in a name this long starts no run, and only extends one.
    _FREQUENT_CHARACTERS_NAME_LENGTH = 200

    def __init__(self, *, name: str, character_positions: Mapping[str, int]) -> None:
        self._name = name
        self._character_positions = character_positions
        if len(name) >= self._FREQUENT_CHARACTERS_NAME_LENGTH:
            most_occurrences = len(name) // 100 + 1
            self._character_positions = {
                character: positions for character, positions in character_positions.items() if positions.bit_count() <= most_occurrences
            }
        # By length, where each run of that many characters starts in the name, read once a candidate asks for that length.
        self._run_positions: dict[int, dict[str, int]] = {1: dict(self._character_positions)}

    def score(self, *, candidate: str) -> float:
        """How near the candidate is to the name, between 0 and 1."""
        total_length = len(candidate) + len(self._name)
        if not total_length:
            return 1.0
        name = self._name
        matched_length = 0
        # The parts of the two names still to compare, each with the length no run they share can exceed.
        parts = [(0, len(candidate), 0, len(name), len(candidate))]
        while parts:
            candidate_start, candidate_end, name_start, name_end, longest_possible = parts.pop()
            run_start, name_run_start, found_length = self._longest_run(
                candidate=candidate,
                candidate_start=candidate_start,
                candidate_end=candidate_end,
                name_start=name_start,
                name_end=name_end,
                longest_possible=min(longest_possible, candidate_end - candidate_start, name_end - name_start),
            )
            run_end, name_run_end = run_start + found_length, name_run_start + found_length
            while run_start > candidate_start and name_run_start > name_start and candidate[run_start - 1] == name[name_run_start - 1]:
                run_start -= 1
                name_run_start -= 1
            while run_end < candidate_end and name_run_end < name_end and candidate[run_end] == name[name_run_end]:
                run_end += 1
                name_run_end += 1
            if run_end == run_start:
                continue
            matched_length += run_end - run_start
            if candidate_start < run_start and name_start < name_run_start:
                parts.append((candidate_start, run_start, name_start, name_run_start, found_length))
            if run_end < candidate_end and name_run_end < name_end:
                parts.append((run_end, candidate_end, name_run_end, name_end, found_length))
        return 2.0 * matched_length / total_length

    def _longest_run(
        self, *, candidate: str, candidate_start: int, candidate_end: int, name_start: int, name_end: int, longest_possible: int
    ) -> tuple[int, int, int]:
        """The first of the longest runs two parts share: where it starts in the candidate and in the name, and its length."""
        best_start, best_name_start, best_length = candidate_start, name_start, 0
        run_start = candidate_start
        while best_length < longest_possible and run_start + best_length < candidate_end:
            # Only a run longer than the best one is looked for.
            length = best_length + 1
            within_name_part = (1 << (name_end - best_length)) - (1 << name_start)
            positions = self._positions_of_runs(length=length).get(candidate[run_start : run_start + length], 0) & within_name_part
            if positions:
                while length < longest_possible and run_start + length < candidate_end:
                    within_name_part >>= 1
                    next_positions = self._character_positions.get(candidate[run_start + length], 0) >> length
                    longer_positions = positions & next_positions & within_name_part
                    if not longer_positions:
                        break
                    positions = longer_positions
                    length += 1
                best_start, best_name_start, best_length = run_start, (positions & -positions).bit_length() - 1, length
            run_start += 1
        return best_start, best_name_start, best_length

    def _positions_of_runs(self, *, length: int) -> dict[str, int]:
        """Where each run of `length` characters starts in the name, as the bits of an integer."""
        known_positions = self._run_positions.get(length)
        if known_positions is not None:
            return known_positions
        run_positions: dict[str, int] = {}
        nb_usable_characters = 0
        for position, character in enumerate(self._name):
            nb_usable_characters = nb_usable_characters + 1 if character in self._character_positions else 0
            if nb_usable_characters >= length:
                start = position + 1 - length
                run = self._name[start : position + 1]
                run_positions[run] = run_positions.get(run, 0) | (1 << start)
        self._run_positions[length] = run_positions
        return run_positions


def close_matches(*, name: str, candidates: Iterable[str], cutoff: float, max_matches: int) -> list[str]:
    """The candidates nearest a name, nearest first, as a refusal offers what its caller most likely meant.

    The answer is `difflib.get_close_matches`'s. difflib's score is computed only for the candidates that may be offered: the
    characters it matches are a common subsequence of the two names, so the longest one, which is quicker to measure, says
    the most a candidate may score. The candidates are compared from the highest such score, and the first that cannot enter
    the matches found so far ends the search.

    Two names of hundreds of characters are scored by the characters they share at their start and at their end, which are read
    in a time proportional to their length and still tell a name from another with a typo in it.

    Args:
        name: The name that matched nothing.
        candidates: The names that may be offered.
        cutoff: How near a candidate must be to be offered, as difflib's similarity ratio, between 0 and 1.
        max_matches: How many candidates are offered at most.

    Returns:
        The candidates offered, nearest first; an empty list when none is near.
    """
    character_positions: dict[str, int] = {}
    # A name this long alone is compared by its ends with every candidate.
    for position, character in enumerate(name if len(name) <= _DIFFLIB_COMPARED_CHARACTERS else ""):
        character_positions[character] = character_positions.get(character, 0) | (1 << position)
    # Each candidate that may be near enough, with the highest score it may have.
    ranked_candidates: list[tuple[float, str]] = []
    for candidate in candidates:
        total_length = len(name) + len(candidate)
        if total_length and 2.0 * min(len(name), len(candidate)) / total_length < cutoff:
            continue
        common_length = (
            _common_ends_length(first=name, second=candidate)
            if total_length > _DIFFLIB_COMPARED_CHARACTERS
            else _longest_common_subsequence_length(character_positions=character_positions, name_length=len(name), candidate=candidate)
        )
        highest_score = 2.0 * common_length / total_length if total_length else 1.0
        if highest_score >= cutoff:
            ranked_candidates.append((highest_score, candidate))
    ranked_candidates.sort(reverse=True)

    scorer = _DifflibScorer(name=name, character_positions=character_positions)
    # The best matches so far, the worst first: equal scores rank by name, as difflib ranks them.
    best_matches: list[tuple[float, str]] = []
    for highest_score, candidate in ranked_candidates:
        if len(best_matches) == max_matches and (highest_score, candidate) <= best_matches[0]:
            break
        if len(name) + len(candidate) > _DIFFLIB_COMPARED_CHARACTERS:
            score = highest_score
        else:
            score = scorer.score(candidate=candidate)
        if score < cutoff:
            continue
        if len(best_matches) < max_matches:
            heapq.heappush(best_matches, (score, candidate))
        else:
            heapq.heappushpop(best_matches, (score, candidate))
    return [candidate for _, candidate in sorted(best_matches, reverse=True)]
