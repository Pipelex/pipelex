"""Small methods drawn at random, whose controllers call each other in every way: shared pipes, loops, loops inside loops."""

import random
from typing import NamedTuple

_HEADER = 'domain = "drawn"\ndescription = "A drawn method"\n'

_NAMES = ("alpha", "beta", "gamma")
_INPUT_CONCEPTS = ("Text", "Markdown", "Text?", "Text!")


class DrawnMethod(NamedTuple):
    """A drawn method: its text, and the codes of its pipes."""

    mthds_content: str
    pipe_codes: list[str]


def _draw_names(*, rng: random.Random, at_least: int = 0) -> list[str]:
    return rng.sample(_NAMES, k=rng.randint(at_least, len(_NAMES)))


def _draw_inputs(*, rng: random.Random, names: list[str]) -> str:
    return "{ " + ", ".join(f'{name} = "{rng.choice(_INPUT_CONCEPTS)}"' for name in names) + " }"


def _draw_step(*, rng: random.Random, pipe_codes: list[str], result: str) -> str:
    fields = [f'pipe = "{rng.choice(pipe_codes)}"', f'result = "{result}"']
    drawn = rng.random()
    if drawn < 0.12:
        fields += ['batch_over = "items"', f'batch_as = "{rng.choice(_NAMES)}"']
    elif drawn < 0.3:
        fields.append("nb_output = 1")
    return "{ " + ", ".join(fields) + " }"


def draw_method(*, rng: random.Random, nb_controllers: int) -> DrawnMethod:
    """Draw a method of `nb_controllers` sequences, parallels and conditions, each calling any of the pipes, over three operators.

    The pipes are named at random, so the order the outcomes of a condition are walked in, a set's, differs from one method
    to the next. The method need not be valid: a controller may declare too few inputs, or a loop have no way out.
    """
    controller_codes = [f"calls_{index}_{rng.randrange(10**6)}" for index in range(nb_controllers)]
    operator_codes = [f"writes_{index}_{rng.randrange(10**6)}" for index in range(3)]
    pipe_codes = [*controller_codes, *operator_codes]
    # A controller is likelier drawn than an operator, so that most methods hold loops.
    drawn_codes = controller_codes * 2 + operator_codes
    pipes: list[str] = []
    for code in controller_codes:
        kind = rng.choice(("PipeSequence", "PipeSequence", "PipeParallel", "PipeCondition", "PipeCondition"))
        output = rng.choice(("Text", "Text?", "Text[]", "Anything"))
        lines = [f"[pipe.{code}]", f'type = "{kind}"', 'description = "Calls other pipes"']
        match kind:
            case "PipeSequence":
                steps = [
                    _draw_step(rng=rng, pipe_codes=drawn_codes, result=rng.choice((*_NAMES, "delta", f"result_{index_step}")))
                    for index_step in range(rng.randint(1, 3))
                ]
                if rng.random() < 0.3:
                    steps.insert(rng.randrange(len(steps) + 1), f'{{ from = "{rng.choice(_NAMES)}", result = "{rng.choice((*_NAMES, "delta"))}" }}')
                lines += [f"inputs = {_draw_inputs(rng=rng, names=_draw_names(rng=rng))}", f'output = "{output}"', f"steps = [{', '.join(steps)}]"]
            case "PipeParallel":
                branches = [
                    _draw_step(rng=rng, pipe_codes=drawn_codes, result=result) for result in rng.sample((*_NAMES, "delta"), k=rng.randint(1, 3))
                ]
                lines += [
                    f"inputs = {_draw_inputs(rng=rng, names=_draw_names(rng=rng))}",
                    'output = "Composite"',
                    f"add_each_output = {rng.choice(('true', 'true', 'false'))}",
                    f"branches = [{', '.join(branches)}]",
                ]
            case _:
                outcomes = {f"choice_{index}": rng.choice(drawn_codes) for index in range(rng.randint(1, 3))}
                default_outcome = "continue" if output == "Text?" and rng.random() < 0.5 else rng.choice(("fail", rng.choice(drawn_codes)))
                lines += [
                    f"""inputs = {{ alpha = "Text", {", ".join(f'{name} = "Text?"' for name in ("beta", "gamma") if rng.random() < 0.6)} }}""",
                    f'output = "{output}"',
                    'expression = "alpha.text"',
                    "outcomes = { " + ", ".join(f'{choice} = "{outcome}"' for choice, outcome in outcomes.items()) + " }",
                    f'default_outcome = "{default_outcome}"',
                ]
        pipes.append("\n".join(lines))
    for code in operator_codes:
        names = _draw_names(rng=rng, at_least=1)
        pipes.append(
            "\n".join(
                (
                    f"[pipe.{code}]",
                    'type = "PipeCompose"',
                    'description = "Writes a text"',
                    f"inputs = {_draw_inputs(rng=rng, names=names)}",
                    f'output = "{rng.choice(("Text", "Text", "Text?"))}"',
                    'template = "' + "".join(f"{{% if {name} %}}{{{{ {name} }}}}{{% endif %}}" for name in names) + '"',
                )
            )
        )
    rng.shuffle(pipes)
    return DrawnMethod(mthds_content=_HEADER + "\n\n" + "\n\n".join(pipes) + "\n", pipe_codes=pipe_codes)
