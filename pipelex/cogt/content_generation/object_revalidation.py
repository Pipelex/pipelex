"""Convert a structured-generation leaf's result into the caller's own class.

The return leg of :mod:`.object_class_resolution`: that module decides which class travels *down* to
the provider, this one decides what comes back *up* to the caller. Both implementations of
``ContentGeneratorProtocol`` need it — the in-process generator here and the workflow arm of our
distributed-execution plugin, which lives in another repo and so cannot reach a ``_``-private helper.
That is why these are public: one home for the ``isinstance``-not-``type`` reasoning and for the dry-run
fidelity-error contract, instead of two copies that only agree until someone edits one.

The two entry points differ by what the leaf handed back: an object (the LLM leaves) or already
serialized data (the structured-search leaf, whose dict-out contract is what keeps a dynamic class
off a distributed orchestrator's wire).
"""

from typing import Any, Literal

from pydantic import BaseModel, ValidationError

from pipelex.cogt.content_generation.exceptions import DryRunObjectFidelityError
from pipelex.cogt.llm.llm_generation import LLMObjectGeneration, LLMObjectListGeneration
from pipelex.core.stuffs.stored_value_content import generation_schema
from pipelex.language.contract_facts import PatternSearchBudget, charging_pattern_searches_to
from pipelex.tools.typing.pydantic_utils import BaseModelTypeVar


def revalidate_leaf_object(
    raw_obj: BaseModel,
    *,
    object_class: type[BaseModelTypeVar],
    is_mock_built: bool,
    dump_mode: Literal["json", "python"] = "python",
) -> BaseModelTypeVar:
    """Convert a leaf-generated object into ``object_class``, unless it already is one.

    On the in-process path the leaf worked from ``object_class``, so the object is already one — note
    ``isinstance``, not ``type(...) is``: instructor does not hand back the class you gave it, it hands
    back ``create_model(cls.__name__, __base__=(cls, OpenAISchema))``, a *subclass*. Either way it needs
    no conversion — and re-validating it would run the caller's validators a **second** time, on data
    they already normalized. A validator that transforms rather than merely rejects (``f"INV-{value}"``, a
    list that gets a default appended) would corrupt its own output, and one that asserts its input is
    not yet normalized would reject valid provider output. Returning it untouched is what makes the
    caller's validator constrain the provider exactly once, which is the whole point of handing the live
    class down.

    The conversion is still needed at the *boundary*: a leaf that ran on a worker holding only the
    serialized assignment returns a plain ``BaseModel`` reconstructed from the JSON schema — never a
    subclass of ``object_class`` — so re-validating its data makes the result the proper subtype (e.g.
    ``StructuredContent``) the caller expects. The short-circuit never fires there today, and carrying it
    anyway is the point of sharing this: a boundary that ever *does* hand back the caller's real class
    (a local activity, an in-process shortcut, a converter change) cannot silently reinstate the double
    validation.

    ``by_alias=True`` keys the dump on the schema's property names. The object being converted was built
    from ``object_class.model_json_schema()``, which pydantic emits **by alias**, so the schema's property
    names are what ``object_class`` accepts on the way back in. The class rebuilt from that schema names
    each field after its property, or, for a property no field can be named after (a keyword, a name that
    is no identifier, an underscore-led one), names the field itself with the property as its alias;
    dumping by alias keeps the round trip keyed on the schema's names whatever class the object came from.
    A rebuilt field the schema shows as optional with no default is left out of the dump while it was left
    out of the input, so ``object_class`` runs the default factory the schema could not describe.

    ``dump_mode`` is the one thing the two boundaries genuinely disagree on. It is
    :meth:`~pydantic.BaseModel.model_dump`'s own mode: an object that crossed a distributed
    orchestrator's payload boundary needs ``"json"``, because some field types only round-trip cleanly
    through their json form. In-process the default ``"python"`` is deliberate and must stay: json mode
    coerces values (``datetime`` → ``str`` and back), and there is no reason to pay that on a path that
    never left the process.

    ``is_mock_built`` carries the dry-run fidelity contract — see :func:`revalidate_leaf_data`.
    """
    if isinstance(raw_obj, object_class):
        return raw_obj
    return revalidate_leaf_data(
        raw_obj.model_dump(mode=dump_mode, serialize_as_any=True, by_alias=True),
        object_class=object_class,
        is_mock_built=is_mock_built,
    )


def revalidate_leaf_data(
    raw_data: dict[str, Any],
    *,
    object_class: type[BaseModelTypeVar],
    is_mock_built: bool,
) -> BaseModelTypeVar:
    """Validate already-serialized leaf data into ``object_class``, with the dry-run fidelity guard.

    Data is never an instance of anything, so there is no short-circuit to make: this validation is the
    single one on its path, and the caller's validators run here exactly once.

    Under the dry-run leaf mock (``run_mode=DRY``) the data was built from a class reconstructed from the
    JSON schema, which cannot carry the custom validators the original class enforces, so
    polyfactory can fill a value the reconstructed class accepts but the original rejects. Set
    ``is_mock_built`` on that path and the ``ValidationError`` is re-raised as a clear typed
    :class:`DryRunObjectFidelityError` naming the class and the ``examples`` / ``mock_format`` remedy.
    That gap cannot occur when the mock was built from the real class — an unsatisfiable invariant fails
    earlier and louder, as ``DryRunMockBuildError`` out of ``build_mock_object``. The guard is scoped to
    the dry path only: a LIVE provider's invalid output keeps its existing ``ValidationError``.

    The data is a model's answer, so it is validated under :func:`generation_schema`, as the leaf that asked for it
    validates one: a stored-value content holds its value, and one holding a ``url`` is refused. The pattern searches of
    the data's fields, list items included, share one budget, as an input's do. A text the work policy refuses to search
    ends the step with the policy's `WorkRefusedError`, except in a mock, which is refused as any other mock is.
    """
    try:
        with generation_schema(), charging_pattern_searches_to(budget=PatternSearchBudget.for_output(lets_work_refusals_out=not is_mock_built)):
            return object_class.model_validate(raw_data)
    except ValidationError as exc:
        if is_mock_built:
            raise DryRunObjectFidelityError.for_object_class(object_class.__name__) from exc
        raise


def revalidate_object_generation(
    *,
    generation: LLMObjectGeneration[Any],
    object_class: type[BaseModelTypeVar],
    is_mock_built: bool,
    dump_mode: Literal["json", "python"] = "python",
) -> LLMObjectGeneration[BaseModelTypeVar]:
    """An LLM leaf's object generation with its object converted into ``object_class``, as :func:`revalidate_leaf_object` does.

    A generation that crossed a host runtime's activity boundary decodes with its object as `GeneratedObjectData`, its
    fields as data, since the bare generation class names no class for it: the caller, which holds ``object_class``,
    validates it here, with ``dump_mode="json"``. The trace of the rendered prompt is kept as it came back.
    """
    # The pattern searches of the object's fields, its list items included, share one budget, as an input's do.
    with charging_pattern_searches_to(budget=PatternSearchBudget.for_output()):
        generated_object = revalidate_leaf_object(
            generation.generated_object, object_class=object_class, is_mock_built=is_mock_built, dump_mode=dump_mode
        )
    return LLMObjectGeneration(generated_object=generated_object, rendered_prompt=generation.rendered_prompt)


def revalidate_object_list_generation(
    *,
    generation: LLMObjectListGeneration[Any],
    object_class: type[BaseModelTypeVar],
    is_mock_built: bool,
    dump_mode: Literal["json", "python"] = "python",
) -> LLMObjectListGeneration[BaseModelTypeVar]:
    """An LLM leaf's object list generation with each object converted into ``object_class``, as :func:`revalidate_object_generation` does."""
    # The pattern searches of every object of the list share one budget, as the values of an input do.
    with charging_pattern_searches_to(budget=PatternSearchBudget.for_output()):
        generated_objects = [
            revalidate_leaf_object(raw_obj, object_class=object_class, is_mock_built=is_mock_built, dump_mode=dump_mode)
            for raw_obj in generation.generated_objects
        ]
    return LLMObjectListGeneration(generated_objects=generated_objects, rendered_prompt=generation.rendered_prompt)
