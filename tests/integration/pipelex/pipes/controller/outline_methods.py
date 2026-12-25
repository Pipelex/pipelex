"""Invented outlines, methods whose every level reaches the level below twice, with or without a way back to the top."""

from collections.abc import Callable

HEADER = 'domain = "invented_outline"\ndescription = "An invented outline whose every level reaches the level below twice"\n'

MakeOutline = Callable[..., str]


def _compose(*, code: str) -> str:
    return f"""
[pipe.{code}]
type = "PipeCompose"
description = "Writes out the note"
inputs = {{ note = "Text" }}
output = "Text"
template = "$note"
"""


def _sequence(*, code: str, steps: dict[str, str]) -> str:
    """A sequence running, for each result name, the pipe it is the result of."""
    return f"""
[pipe.{code}]
type = "PipeSequence"
description = "Runs its steps in order"
inputs = {{ note = "Text" }}
output = "Text"
steps = [{", ".join(f'{{ pipe = "{pipe}", result = "{result}" }}' for result, pipe in steps.items())}]
"""


def _parallel(*, code: str, branches: dict[str, str]) -> str:
    return f"""
[pipe.{code}]
type = "PipeParallel"
description = "Runs its branches at once"
inputs = {{ note = "Text" }}
output = "Composite"
add_each_output = true
branches = [{", ".join(f'{{ pipe = "{pipe}", result = "{result}" }}' for result, pipe in branches.items())}]
"""


def _condition(*, code: str, outcomes: list[str], output: str = "Text") -> str:
    return f"""
[pipe.{code}]
type = "PipeCondition"
description = "Chooses the next pipe"
inputs = {{ note = "Text" }}
output = "{output}"
expression = "note.text"
outcomes = {{ {", ".join(f'choice_{index} = "{outcome}"' for index, outcome in enumerate(outcomes))} }}
default_outcome = "fail"
"""


def sequence_outline(*, depth: int, has_loop: bool) -> str:
    """Sequences each running the level below twice; with a loop, a condition under the last level may start over from the top."""
    levels = [_sequence(code=f"level_{index}", steps=dict.fromkeys(("first", "second"), f"level_{index + 1}")) for index in range(depth)]
    if has_loop:
        levels += [_condition(code=f"level_{depth}", outcomes=["last", "level_0"]), _compose(code="last")]
    else:
        levels.append(_compose(code=f"level_{depth}"))
    return HEADER + "".join(levels)


def single_sequence_outline(*, depth: int, has_loop: bool) -> str:
    """Sequences each running the level below once, and the last one the level it may start over from."""
    levels = [_sequence(code=f"level_{index}", steps={"only": f"level_{index + 1}"}) for index in range(depth)]
    if has_loop:
        levels += [_condition(code=f"level_{depth}", outcomes=["last", "level_0"]), _compose(code="last")]
    else:
        levels.append(_compose(code=f"level_{depth}"))
    return HEADER + "".join(levels)


def parallel_outline(*, depth: int, has_loop: bool) -> str:
    """Parallels each running the level below twice at once."""
    levels = [_parallel(code=f"level_{index}", branches=dict.fromkeys(("first", "second"), f"level_{index + 1}")) for index in range(depth)]
    if has_loop:
        levels += [_condition(code=f"level_{depth}", outcomes=["last", "level_0"], output="Anything"), _compose(code="last")]
    else:
        levels.append(_compose(code=f"level_{depth}"))
    return HEADER + "".join(levels)


def condition_outline(*, depth: int, has_loop: bool, prefix: str = "side") -> str:
    """Two conditions per level, each choosing between the two pipes of the level below; with a loop, one of the last ones may
    choose a sequence that starts over from the top. `prefix` names the pipes.
    """
    levels: list[str] = []
    for index in range(depth):
        for side in range(2):
            outcomes = [f"{prefix}_{other_side}_{index + 1}" for other_side in range(2)]
            if has_loop and index == depth - 1 and side == 0:
                outcomes.append(f"{prefix}_start_over")
            levels.append(_condition(code=f"{prefix}_{side}_{index}", outcomes=outcomes))
    levels += [_compose(code=f"{prefix}_{side}_{depth}") for side in range(2)]
    if has_loop:
        levels.append(_sequence(code=f"{prefix}_start_over", steps={"again": f"{prefix}_0_0"}))
    return HEADER + "".join(levels)


def conditions_only_outline(*, depth: int, has_loop: bool) -> str:
    """The condition outline whose loop holds nothing but conditions: one of the last ones chooses the top one itself."""
    outline = condition_outline(depth=depth, has_loop=False)
    if has_loop:
        last_choices = f'choice_0 = "side_0_{depth}", choice_1 = "side_1_{depth}" }}'
        outline = outline.replace(last_choices, f'choice_0 = "side_0_{depth}", choice_1 = "side_0_0" }}', 1)
    return outline


def round_table(*, nb_pipes: int) -> str:
    """Conditions each choosing any of the others, or the pipe that ends."""
    codes = [f"seat_{index}" for index in range(nb_pipes)]
    return (
        HEADER
        + "".join(_condition(code=code, outcomes=[*(other for other in codes if other != code), "last"]) for code in codes)
        + _compose(code="last")
    )


def wide_outline(*, nb_levels: int, nb_pipes_per_level: int, nb_steps: int) -> str:
    """A large method without a loop: each sequence of a level runs several pipes of the level below."""
    levels = [
        _sequence(
            code=f"level_{index}_{position}",
            steps={f"result_{step}": f"level_{index + 1}_{(position + step) % nb_pipes_per_level}" for step in range(nb_steps)},
        )
        for index in range(nb_levels)
        for position in range(nb_pipes_per_level)
    ]
    levels += [_compose(code=f"level_{nb_levels}_{position}") for position in range(nb_pipes_per_level)]
    return HEADER + "".join(levels)


def filing_outline(*, nb_names: int, nb_calls: int) -> str:
    """A sequence calling many times one that stores many names."""
    return (
        HEADER
        + _compose(code="last")
        + _sequence(code="file_notes", steps={f"note_{index}": "last" for index in range(nb_names)})
        + _sequence(code="file_all", steps={f"filed_{index}": "file_notes" for index in range(nb_calls)})
    )


def disagreeing_outline(*, depth: int) -> str:
    """Two conditions per level, each choosing between the two pipes of the level below, down to two sequences storing `kept`
    under different concepts.
    """
    conditions = [
        _condition(code=f"side_{side}_{index}", outcomes=[f"side_{other_side}_{index + 1}" for other_side in range(2)])
        for index in range(depth)
        for side in range(2)
    ]
    keepers = [_sequence(code=f"side_{side}_{depth}", steps={"kept": f"write_{side}", "written": "write_0"}) for side in range(2)]
    remark = '\n[concept.Remark]\ndescription = "A remark"\nrefines = "Text"\n'
    writers = [_compose(code="write_0"), _compose(code="write_1").replace('output = "Text"', 'output = "Remark"')]
    return HEADER + remark + "".join([*conditions, *keepers, *writers])


def one_note_outline(*, depth: int) -> str:
    """Sequences each asking the level below for one note, twice: the second time with the first answer, which may be absent."""
    levels = [
        f"""
[pipe.level_{index}]
type = "PipeSequence"
description = "Asks for one note, then for the notes about it"
inputs = {{ note = "Text?" }}
output = "Text[]"
steps = [{{ pipe = "level_{index + 1}", result = "note", nb_output = 1 }}, {{ pipe = "level_{index + 1}", result = "notes" }}]
"""
        for index in range(depth)
    ]
    last_level = f"""
[pipe.level_{depth}]
type = "PipeSequence"
description = "Lists the notes"
inputs = {{ note = "Text?" }}
output = "Text[]"
steps = [{{ pipe = "list_notes", result = "notes" }}]

[pipe.list_notes]
type = "PipeLLM"
description = "Lists the notes"
inputs = {{ note = "Text" }}
output = "Text[]"
prompt = "$note"
"""
    return HEADER + "".join(levels) + last_level


def optional_inputs_outline(*, depth: int, nb_inputs: int) -> str:
    """Sequences each asking the level below for one value, and passing on the same optional inputs."""
    names = [f"note_{index}" for index in range(nb_inputs)]
    inputs = ", ".join(f'{name} = "Text?"' for name in names)
    levels = [
        f"""
[pipe.level_{index}]
type = "PipeSequence"
description = "Asks for one value"
inputs = {{ {inputs} }}
output = "Anything"
steps = [{{ pipe = "level_{index + 1}", result = "only", nb_output = 1 }}]
"""
        for index in range(depth)
    ]
    last_level = f"""
[pipe.level_{depth}]
type = "PipeCompose"
description = "Writes out the notes it is given"
inputs = {{ {inputs} }}
output = "Text"
template = "{"".join(f"{{% if {name} %}}{{{{ {name} }}}}{{% endif %}}" for name in names)}"
"""
    return HEADER + "".join(levels) + last_level


def one_note_parallel(*, depth: int) -> str:
    """A parallel keeping its results to itself, each of its branches asking the note outline for one note."""
    branches = ", ".join(f'{{ pipe = "level_0", result = "{result}", nb_output = 1 }}' for result in ("first", "second"))
    parallel = f"""
[pipe.ask_twice]
type = "PipeParallel"
description = "Asks for a note twice at once"
inputs = {{ note = "Text?" }}
output = "Composite"
add_each_output = false
branches = [{branches}]
"""
    return one_note_outline(depth=depth) + parallel
