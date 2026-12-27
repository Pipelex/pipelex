r"""The schema a structured call sends to OpenAI's strict structured outputs, which accept only part of JSON Schema.

A schema sent as strict and holding a keyword OpenAI does not take is refused with the whole request. Two keywords a
pipelex class can write are concerned:

- a `format` outside a fixed list (`OPENAI_STRICT_STRING_FORMATS`, from the "Supported schemas" section of OpenAI's
  structured outputs guide), such as the standard's `uri`;
- a `pattern` in syntax OpenAI does not read. A lookahead or a lookbehind, which pydantic up to 2.13 writes for the text
  form of every `Decimal`, gets an HTTP 400, and `\b` or a backreference an HTTP 500, which reads as an outage. The rule
  is the one every provider shares (`pipelex/cogt/llm/provider_schema_keywords.py`).

The Responses worker sends the schema as a function tool, through instructor's `RESPONSES_TOOLS` mode, with no `strict` of
its own. OpenAI makes such a tool strict when it takes the whole schema. For a `format` or a mapping it does not take, it
generates the answer without that constraint, saying so only in the response. A refused `pattern` fails the request all
the same. So the class handed to instructor there writes its schema without either, which keeps the tool strict, and names
each in its node's description so the model still reads it, while every validator stays the caller's: a text field stating
`uri` keeps asserting it on the value the model writes, a `Decimal` its digits and its bounds, and a value breaking one is
re-asked or refused as any other validation failure. That mode also writes the schema into `text.format`, which the worker
sends as not strict, since a strict one takes no mapping field, such as a `dict[str, str]` (`make_responses_instructor`).

The Chat Completions worker sends the schema as the response format for a model whose structure method names
instructor's `JSON_SCHEMA` mode. It asks for one that is not strict, for the same reason. OpenAI then takes every
pattern, but Claude, behind a gateway, refuses a lookaround or a `\b` all the same, so the class sent in that mode leaves
out the same keywords.

The other workers that send a JSON schema treat it each in its own way. Mistral's JSON-schema response format refuses the
patterns OpenAI does and takes every format, so the Mistral worker leaves out the patterns alone, in that mode only. The
Anthropic worker sends no pattern as a constraint, whichever mode its model is configured with. Gemini's schema allows any
format value and any pattern (what it does not take, a mapping, is the subject of
`pipelex/providers/google/google_json_schema.py`). The tool and JSON modes of all of them take every format and every
pattern.
"""

from pipelex.cogt.llm.provider_schema_keywords import accepted_schema_class
from pipelex.tools.typing.pydantic_utils import BaseModelTypeVar

# The string formats OpenAI's strict structured outputs accept, as their guide lists them.
OPENAI_STRICT_STRING_FORMATS: frozenset[str] = frozenset({"date-time", "time", "date", "duration", "email", "hostname", "ipv4", "ipv6", "uuid"})


def openai_strict_schema_class(*, schema: type[BaseModelTypeVar]) -> type[BaseModelTypeVar]:
    """The class to hand instructor for a strict OpenAI schema: `schema` itself, or a subclass writing no keyword OpenAI refuses."""
    return accepted_schema_class(schema=schema, accepted_formats=OPENAI_STRICT_STRING_FORMATS)
