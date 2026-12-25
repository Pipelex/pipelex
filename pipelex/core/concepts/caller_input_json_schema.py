"""The JSON Schema of what a caller sends: the content models read at the input position.

The standard reads one native differently by position (`FormPosition` in
`pipelex/pipeline/input_form.py` states the rule for the input-form descriptor): a caller supplies
a `YesNo` as its verdict alone, while a producer may report a probability beside it. The content
class, `YesNoContent`, holds both, because the runtime holds whatever a producer reported. So the
JSON Schema pydantic generates from that class states the output position, and an input contract
rendered from it would ask a caller for a probability nobody fills in a form, and would give a
`YesNo` two properties where every native scalar's content has one key a form wraps its value in.

`CallerInputJsonSchema` is the generator of every published schema (`PublishedJsonSchema`, which leaves out the fields
marked `exclude=True`) with that one row read for the input position:
every model that is a `YesNoContent`, the native's own class or the class of a concept that refines
`YesNo`, loses its producer-only member, at every depth, a structure's `YesNo` field included,
since a nested model is rendered through the same hook as its `$defs` entry. Nothing else changes,
so the two positions cannot drift apart on any other native.

It is a schema of the caller's side only. The runtime still accepts a `YesNo` carrying a probability
inside the explicit `{concept, content}` envelope, which is the escape hatch for a caller passing a
producer's measure on; the contract a form is built from simply does not ask for one.
"""

from pydantic.json_schema import JsonSchemaValue
from pydantic_core import core_schema
from typing_extensions import override

from pipelex.core.concepts.published_shape import PublishedJsonSchema
from pipelex.core.stuffs.yes_no_content import YES_NO_PRODUCER_ONLY_FIELD, YesNoContent


class CallerInputJsonSchema(PublishedJsonSchema):
    """The published JSON Schema generator, reading `YesNo` at the input position: the verdict alone."""

    @override
    def model_schema(self, schema: core_schema.ModelSchema) -> JsonSchemaValue:
        json_schema = super().model_schema(schema)
        model_class = schema["cls"]
        # A class that marks the producer's measure `exclude=True` already states none of it.
        if issubclass(model_class, YesNoContent) and not model_class.model_fields[YES_NO_PRODUCER_ONLY_FIELD].exclude:
            # Indexing rather than `.pop(key, None)`: a renamed member must fail the render loudly
            # (the contract builder turns a `KeyError` into its structured error), never leave the
            # producer's measure quietly on the caller's side.
            del json_schema["properties"][YES_NO_PRODUCER_ONLY_FIELD]
        return json_schema
