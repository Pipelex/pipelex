"""The name a structured call gives the provider for the output class, which providers limit in length.

instructor sends the output class's name as the name of the tool, or of the JSON schema, and a concept's generated class
is named `<domain>__<ConceptCode>`, as long as its domain and code make it. A provider refuses the whole request, with an
HTTP 400, when the name is over its limit. Measured on 2026-12-18 through pipelex's workers, each refusal stating the
limit: 64 characters for OpenAI, on both its Responses and Chat Completions APIs, 128 for Anthropic and for Gemini's
function calling, and 256 for Mistral.

One limit, the strictest, holds for every worker, because a worker does not tell which provider reads the request: the
Chat Completions and Anthropic workers also serve other providers and gateways, whose limits are their own.

Only what is sent is shortened. The class handed to instructor is a subclass carrying the shortened name, so the name
instructor expects back is the one it sent, and once the answer is parsed its class takes the original name back, since
the runtime reads a content's class by that name: the class markers of a transported working memory, for one.
"""

import hashlib
import re
from typing import Any, cast

from pydantic import ConfigDict

from pipelex.tools.typing.pydantic_utils import BaseModelTypeVar

# The longest name every provider measured accepts, which is OpenAI's limit.
MAX_PROVIDER_SCHEMA_NAME_LENGTH = 64

_NAME_HASH_LENGTH = 8
_REFUSED_NAME_CHARACTER = re.compile(r"[^a-zA-Z0-9_-]")


def provider_schema_name(*, class_name: str) -> str:
    """The name to send for a class: its own within the limit, otherwise its beginning and a short hash of the whole.

    The hash is of the full name, so two long names sharing a beginning stay distinct, and it is the same in every process.
    """
    if len(class_name) <= MAX_PROVIDER_SCHEMA_NAME_LENGTH:
        return class_name
    name_hash = hashlib.sha256(class_name.encode("utf-8")).hexdigest()[:_NAME_HASH_LENGTH]
    prefix = class_name[: MAX_PROVIDER_SCHEMA_NAME_LENGTH - _NAME_HASH_LENGTH - 1]
    return f"{_REFUSED_NAME_CHARACTER.sub('_', prefix)}_{name_hash}"


def provider_schema_class(*, schema: type[BaseModelTypeVar]) -> type[BaseModelTypeVar]:
    """The class to hand instructor: `schema` itself, or a subclass under the shortened name when its name is too long.

    instructor reads the name from the class's `__name__` in some modes and from its JSON schema's title in others, so
    the subclass carries the shortened name in both. Its validator keeps the title of the caller's class, by which a
    refused answer's errors are located (`pipelex.tools.typing.pydantic_utils.located_validation_errors`). The answer
    must go through `restore_schema_class_name` before it leaves the worker.
    """
    sent_name = provider_schema_name(class_name=schema.__name__)
    if sent_name == schema.__name__:
        return schema

    def model_json_schema(  # kw-only: ignore (pydantic's own classmethod, called positionally by its callers)
        cls: type[BaseModelTypeVar],
        *args: Any,
        **kwargs: Any,
    ) -> dict[str, Any]:
        parent_schema_writer: Any = super(named_class, cls)
        json_schema = cast("dict[str, Any]", parent_schema_writer.model_json_schema(*args, **kwargs))
        # Not once the class has its own name back: it then writes the schema of the caller's class
        if cls.__name__ == sent_name:
            json_schema["title"] = sent_name
        return json_schema

    namespace: dict[str, Any] = {
        "__module__": schema.__module__,
        "__qualname__": schema.__qualname__,
        "__doc__": schema.__doc__,
        "model_config": ConfigDict(title=schema.model_config.get("title") or schema.__name__),
        "model_json_schema": classmethod(model_json_schema),
    }
    # Built through the class's own metaclass, as any subclass of it is
    model_metaclass: Any = cast("Any", type(schema))
    named_class = cast("type[BaseModelTypeVar]", model_metaclass(sent_name, (schema,), namespace))
    return named_class


def restore_schema_class_name(*, answer: BaseModelTypeVar, schema: type[BaseModelTypeVar]) -> BaseModelTypeVar:
    """Give the answer's class the name of `schema` back, when the request was sent under a shortened one.

    The answer is an instance of a class made for this one call, by `provider_schema_class` or by instructor over it, so
    renaming it reaches nothing else. It is then what an answer sent under an unshortened name is: an instance of a
    subclass of `schema` bearing its name.
    """
    sent_name = provider_schema_name(class_name=schema.__name__)
    answer_class = type(answer)
    if sent_name != schema.__name__ and answer_class.__name__ == sent_name:
        answer_class.__name__ = schema.__name__
    return answer
