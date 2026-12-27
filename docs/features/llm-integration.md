---
title: "LLM Integration"
description: "Pipelex LLM integration: text generation, structured outputs, vision models, templating styles, and system prompt inheritance. Write once, run on any supported model."
---

# LLM Integration

Deep integration with large language models for text generation, structured outputs, and vision tasks.

## Overview

Pipelex provides a unified interface for working with LLMs across providers. Write your prompt once, run it on any supported model. The runtime handles provider-specific API differences, token management, and response parsing.

## Structured Output Generation

Two approaches for structured outputs:

- **Two-step** — Generate text first, then parse into a structured concept. More reliable for complex schemas.
- **Direct JSON** — Generate structured JSON directly from the LLM using provider-native structured output features.

The schema a provider is shown is the structure's own JSON Schema, adapted only where the provider refuses part of it. OpenAI's strict structured outputs, under which the OpenAI Responses worker has an answer generated whenever OpenAI takes the whole schema, accept the string formats `date-time`, `time`, `date`, `duration`, `email`, `hostname`, `ipv4`, `ipv6` and `uuid`, and no other: the schema sent to OpenAI leaves such a format out, `uri` among them, and names it in the field's description, while the structure's validators still check the value the model writes (`pipelex/providers/openai/openai_strict_schema.py`). A field holding a mapping, such as a `dict[str, str]`, has no strict form at all, so OpenAI generates a structure with one, a `JSON` output included, without the strict constraint, on its other fields too: the model still reads the schema, and an answer that does not fit it fails the structure's validation and is asked again. The OpenAI Chat Completions worker adapts the schema the same way for a model whose `structure_method` is a JSON-schema response format, because Claude refuses part of it there when it answers behind a gateway. It sends that schema as one that is not strict, since a strict one takes no field holding a mapping, and the model's answer is validated as strictly as in every other mode.

A `pattern` constrains what the model writes only when it is written wholly in the syntax that OpenAI, Mistral and Python all read the same way. A provider refuses the whole request for a pattern it cannot read, and OpenAI does so with an HTTP 500 for a `\b`, which looks like an outage. That syntax is the same for every provider (`pipelex/cogt/llm/provider_schema_keywords.py`):

- literal characters, `.`, `^`, `$` and `|`;
- the escapes `\d`, `\D`, `\w`, `\W`, `\s`, `\S`, `\n`, `\r`, `\t`, `\f` and `\v`, `\xHH`, `\uHHHH` except for a surrogate, and an escaped punctuation character other than `\<` and `\>`;
- character classes such as `[A-Z0-9-]`, which neither open on `]` nor hold a bare `[`, `&&`, `--` or `~~`;
- groups, capturing `(…)` or not `(?:…)`;
- one quantifier after a character, a class or a group: `*`, `+`, `?`, `{n}`, `{n,}` or `{n,m}`, greedy or lazy.

Any other pattern, such as one with a lookaround, `\b`, a backreference, a named group or an inline flag, is left out of the schema and named in the field's description, so the model still reads it. The structure's validation checks the value against it all the same, and a value that breaks it is asked again. This also covers a `Decimal` field of a structure class, for which pydantic up to 2.13 writes a pattern with a lookahead. When such a pattern applies to the keys of a mapping, the mapping is described as taking any key, and the validation checks the keys.

Patterns are treated this way in the schemas sent to OpenAI as described above, and in the schema sent to Mistral for a model whose `structure_method` is `instructor/mistral_structured_outputs`, where every format is kept because Mistral takes them all. Everywhere else a pattern is never a reason for a refusal, and the schema keeps every format and every pattern as it is: Gemini's schema allows any of them, the tool and JSON modes of the other providers send no strict schema, and the Anthropic worker sends no pattern as a constraint.

To limit the length of a text, state `min_length` and `max_length` rather than a pattern such as `^.{2,40}$`. Claude refuses a count on `.`, `\D`, `\W`, `\S` or a negated class when it is given a JSON-schema response format behind a gateway, and such a pattern is not left out. A count on a group that repeats characters already counted, such as `^(?:[A-Z]{1,50}){1,50}$`, is sent too, and is refused by OpenAI and Mistral for its size: write one count instead.

The OpenAI Responses worker sends the schema twice, in the function tool the model answers through and in the request's `text.format`, and OpenAI bills both copies as input tokens. The second one is kept on purpose, because some models answer less well without it: on generated documents, `gpt-6-luna` and `gpt-5.4-nano` then more often gave a value to an optional field the document left empty, where they should have answered null, such as a delivery address copied from the buyer's. The second copy also brings some prompts to the 1,024 tokens from which OpenAI caches them, which makes repeated calls cheaper.

A mapping is described to Gemini another way. The field a Gemini request usually states its schema in takes none, so a structure holding a mapping, a `JSON` output or a structure class that allows extra fields included, is sent in the request's other field, as a standard JSON Schema (`pipelex/providers/google/google_json_schema.py`). Gemini ignores part of a standard schema there, which is written in a form it follows: a choice of one value is sent as an `enum`, the description of a field holding another structure is sent beside a choice of that one structure, a mapping whose keys are listed, by an enum for instance, is sent as one optional property per key, and a mapping whose keys follow a pattern is sent without that pattern, which the structure's validation still checks. Two shapes a structure class written in Python can have go there as well, because the usual field cannot state them: a class it holds that refers to itself, such as a tree whose `children` are trees, and a choice whose values are not texts, such as a `Literal[1, 2]` or an `IntEnum`. Gemini refuses a class that refers to itself through required values alone, such as a linked list whose `next` takes null but has no default, so one property of each such loop is sent as optional, its description saying that it is required, and an answer that leaves it out is asked again. Any other structure is sent in the usual field.

In that usual field, a structure or an enum is written in place of the field that holds it, and the Google SDK drops the field's own description when it does so. The description is therefore written first in the description of the structure or enum sent there, followed by the one the structure has itself, so the model reads both (`pipelex/providers/google/google_field_descriptions.py`). With a field `returned`, described as "The book the reader gave back", that holds a `Book`, described as "A book of the library", Gemini is shown "The book the reader gave back" then "A book of the library". This holds for a required field and an optional one, at any depth, and with either of the backend's structure methods. A list of structures keeps its description without it. By default the prompt also ends with a text describing the output structure, these descriptions included, so the schema is their only source when `is_structure_prompt_enabled` is `false` under `[inference.llm]`.

The provider is also given a name for the schema, as the name of the tool the model calls or of the JSON schema it fills, and that name is the concept's class name, `<domain>__<ConceptCode>`. Providers limit its length and refuse the whole request beyond it: 64 characters for OpenAI, 128 for Anthropic and Gemini, 256 for Mistral. A name over 64 characters, the `ListOf` that opens the name of a list included, is therefore sent as its beginning followed by a short hash of the whole name, so that `legal_tools_Contract_review_of_supplier_agreements__AgreementsWithTheirAppendix` is sent as `legal_tools_Contract_review_of_supplier_agreements__Agr_5e64caaa` (`pipelex/cogt/llm/provider_schema_name.py`). The strictest limit holds for every provider, because the worker for one provider's API also serves other providers and gateways. Only the name sent changes: the class, the concept's reference, the stored outputs and the generated code keep the full name, and a shorter name is sent as it is. A structure class written in Python is sent under its class name too, never under a `title` its `model_config` states, which is free text a provider may refuse as a name.

See [`PipeStructure`](../building-methods/pipes/pipe-operators/PipeStructure.md) for direct text-to-structure conversion, [`PipeLLM`](../building-methods/pipes/pipe-operators/PipeLLM.md) for direct JSON generation, and [Build-time Elaboration](../under-the-hood/build-time-elaboration.md) for how `structuring_method = "preliminary_text"` is rewritten into a two-step sequence at load time.

## Vision Language Models

Include images and PDFs directly in LLM prompts using `@variable` syntax. Support for single documents, multiple documents, and mixed content (text + images + PDFs). The runtime automatically handles document rendering and provider-specific vision API formats.

On a Mistral model whose catalog entry declares `pdf` among its inputs, the prompt's documents reach the model in structured-output requests as well as in text requests: each one is sent as a `document_url` part beside the text and images, so a structured answer reads the documents rather than the text alone.

## Templating Style

Choose how a pipe's inputs are tagged into its prompt — XML tags, back-tick fences, square brackets, or no tag at all. It is declared on the pipe (`templating_style`), with one runtime default for everything that declares nothing, so the same method renders the same prompt shape on every model.

See [Templating Style](../building-methods/templating-style.md).

## System Prompt Inheritance

Define system prompts at the domain level and have them automatically inherited by all PipeLLM operators in that domain. Individual pipes can override the domain-level system prompt when needed.

## Model Presets

Named configurations (temperature, max tokens, model selection, etc.) for consistent model behavior. Define presets once in the model deck, then reference them by name across all your pipelines using `$preset_name` syntax.

See [Optimize Cost & Quality](../building-methods/configure-ai-llm-to-optimize-methods.md).
