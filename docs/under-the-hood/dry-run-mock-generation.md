---
title: "Dry Run Mock Generation"
description: "Learn how Pipelex generates format-compliant mock data for dry runs — validating pipeline structure without calling inference APIs."
---

# Dry Run Mock Generation

Dry runs validate pipeline structure without executing inference. This requires generating mock `StuffContent` objects that satisfy Pydantic field constraints. The `DryRunFactory` system produces format-compliant mock values for fields with validation rules (e.g., snake_case identifiers, PascalCase concept codes).

---

## Why Mock Generation Matters

The structures a method declares can enforce format constraints via `field_validator` or `model_validator`:

```python
class ComponentRecord(StructuredContent):
    component_code: str  # A validator requires snake_case
    concept_code: str  # A validator requires PascalCase
```

Standard mock generators (like Polyfactory) produce random strings like `"uygNjiAuDMOtZEyibgHw"` which fail validation. The dry run system addresses this at two levels:

1. **Field-level**: Generate values matching expected formats (snake_case, PascalCase, concept refs, etc.)
2. **Model-level**: Bypass validators using `factory_use_construct=True` for the mocks of inputs, and build the mock again with other values when a class refuses it for a generated object (see [When a Class Refuses Its Mock](#when-a-class-refuses-its-mock))

A mock also decides what a dry run reaches: a template loops up to a number, divides by it or iterates between two dates. So its values are ones a template can use, and the same on every dry run. A method then gets one verdict, whatever the process, the machine or the day:

- [**Usable values**](#numbers-and-dates-a-template-can-use): numbers are small, whole and positive, and numbers and dates increase in the order a structure declares them.
- [**One draw per place**](#one-seed-per-mock): each mock draws from a random generator seeded from where it stands in the method.

---

## When Dry Run Mock Generation Is Used

```mermaid
flowchart TD
    A[pipelex validate --all] --> B[BundleValidator.validate_pipes]
    B --> C[WorkingMemoryFactory.make_mock_inputs]
    C --> D[DryRunFactory.make_dry_run_factory]
    D --> E[Polyfactory with custom providers]

    F[PipeLLM dry run] --> G[cogt leaf: dry_llm_gen_object in dry_mock.py]
    G --> H[DryRunFactory.make_dry_run_factory]
    H --> E

    I[PipeCompose dry run] --> J[StructuredContentComposer.compose]
    J --> K[model_validate with resolved values]
```

A dry run does not swap in a special content generator: `run_mode=DRY` rides `CogtRunParams` on every cogt assignment, and each inference leaf (`llm_generate`, the `*_and_store` image/extract leaves, search, judgment, templating) branches to its `dry_*` mock helper in `dry_mock.py` — identically whether the leaf runs inline or inside a Temporal activity.

| Trigger | Entry Point | Mock Generation |
|---------|-------------|-----------------|
| `pipelex validate` | `BundleValidator.validate_pipes()` | `WorkingMemoryFactory.make_mock_inputs()` |
| `PipeLLM` output in dry mode | `dry_llm_gen_object()` / `dry_llm_gen_object_list()` (cogt leaf, `dry_mock.py`) | `DryRunFactory` via the caller's class in-process, via the schema-reconstructed class on a worker |
| `PipeSearch` structured output in dry mode | `dry_search_gen_structured_object()` in-process / `dry_search_gen_structured()` on a worker (cogt leaf, `dry_mock.py`) | Same split as `PipeLLM`; the worker arm dumps its mock to a dict, because the leaf's result crosses the boundary as data |
| `PipeFunc` output in dry mode | `WorkingMemoryFactory.make_mock_content()` | `DryRunFactory` (with explicit field constraints) |
| `PipeCompose` in dry mode | `StructuredContentComposer.compose()` | Uses resolved values from working memory; a `from` path they cannot follow fails the dry run |

---

## Architecture

### MockFormat Enum

Located at `pipelex/cogt/content_generation/dry_run_factory.py`, the `MockFormat` enum defines all supported mock value formats:

```python
class MockFormat(StrEnum):
    SNAKE_CASE = "snake_case"
    PASCAL_CASE = "pascal_case"
    CONCEPT_REF = "concept_ref"
    IGNORE = "ignore"
    DICT_SNAKE_KEY_PASCAL_VALUE = "dict_snake_key_pascal_value"
    DICT_SINGLE_EXTRACT_INPUT = "dict_single_extract_input"
```

### DryRunFactory

The factory dynamically creates a Polyfactory `ModelFactory` subclass with field-specific providers:

```python
class DryRunFactory:
    @classmethod
    def generate_snake_case_code(cls) -> str:
        suffix = "".join(MOCK_RANDOM.choices(string.ascii_lowercase, k=4))
        return f"mock_{suffix}"  # e.g., "mock_abcd"

    @classmethod
    def generate_pascal_case_code(cls) -> str:
        suffix = "".join(MOCK_RANDOM.choices(string.ascii_lowercase, k=4))
        return f"Mock{suffix.capitalize()}"  # e.g., "MockAbcd"

    @classmethod
    def generate_concept_ref(cls) -> str:
        return f"{cls.generate_snake_case_code()}.{cls.generate_pascal_case_code()}"
        # e.g., "mock_abcd.MockCdef"

    @classmethod
    def build_mock(cls, factory: type[ModelFactory[BaseModelTypeVar]], /, **build_values: Any) -> BaseModelTypeVar: ...

    @classmethod
    def make_dry_run_factory(
        cls,
        object_class: type[BaseModelTypeVar],
        *,
        snake_case_field_names: set[str] | None = None,
        pascal_case_field_names: set[str] | None = None,
    ) -> type[ModelFactory[BaseModelTypeVar]]: ...
```

`make_dry_run_factory` makes the factory of a class, and `build_mock` is the one place that builds a mock from it.

The factory of a class is made once and kept on the class itself, keyed by the two sets of field names, so every later mock of that class reuses it and it is released with the class, a library's classes with their library. Polyfactory would otherwise build its provider map again for every field it fills and make a new factory class for every nested object it builds: both are kept on the factory class as well, and made again only when what the provider map is made of changes (the factory's Faker and random instances, or the providers registered on every factory). A kept factory holds no state of a build, so each mock draws values of its own and each nested object still counts against the dry run's budget of mock items, an object with more than `MOCK_FIELDS_PER_ITEM` fields as several items.

---

## Numbers and Dates a Template Can Use

A template may loop up to a number, index with it, or divide by it or by its difference from another. `mock_number` (`contract_fact_mocks.py`) and `temporal_mocks.py` give values that such a template can take:

- **A number is whole, positive and small.** With no bound it lies in `MOCK_NUMBER_WINDOW`, which starts at 2 so that a loop up to it iterates more than once. The first numbers of a mock are among the lowest, so a few nested loops stay far below a template's render budget. A field that takes both whole and fractional numbers is given a whole one, or a fraction when its bounds have no whole number inside but zero.
- **Bounds move the window to the nearest numbers they allow.** Where they hold few whole numbers, a mock takes those strictly inside them, as a template may divide by the distance to a bound: 0 to 10 gives 1 to 9. When fewer than five are inside, too few to tell a mock from its neighbours, the bounds join them, then the other negative numbers: 1 to 5 gives 1 to 5. A range with no whole number inside but zero gives a fraction where the field takes one, so a score from 0 to 1 is never 0 nor 1. Zero comes last: a mock is zero only when the bounds allow nothing else. An infinite bound bounds nothing.
- **A date is counted from a fixed day**, never from today, and so are a datetime and pydantic's past and future dates.
- **Values increase in the order the structure declares them.** A mock ranks its numbers, dates, datetimes, times and durations, each kind apart, and turns each rank into a value. A `first_day` declared before `last_day` comes before it, so a loop over the days between them iterates. The values of a nested structure are ranked where it stands, and a later item of a list holds greater values than the one before it. A kind starts over from its lowest values once it has used all those it takes, so in a narrow range a later number may be lower than an earlier one.
- **The mock inputs of a run are ranked together**, in the order the pipe declares them, so no two of them share an unbounded number. No output of a pipe shares one with them either: the values of consecutive ranks are `RANK_SPACING` apart, and an input and an output take different ones of the numbers in between.

A field's `examples` and its mock format come before all of these: a field with examples takes one of them.

### Texts Drawn from a Pattern

A text field with a `pattern` takes texts drawn from it. The texts of a site, which is a pattern with the lengths and the format stated beside it, are numbered: they are drawn in one order seeded from the site, no two are the same, and a mock takes the text of the number its rank gives it. So the items of a list hold different references, and a text depends on the site and the number alone, never on which mock asked first.

How to draw from a pattern is planned once, and each text of a site is drawn once: the dry run's tally of mock items keeps the texts, or the open scope of mocks (`scoped_mock_draws`) where no tally counts, as for the mock inputs of a validation called directly. A site draws no other text once its draws have taken `_SITE_DRAW_STEPS` steps, or give no new text, and its later mocks then start over from its first text, so a long list of objects costs no more draws than a short one. When a `min_length` asks for more than the few repeats a draw makes of an open repeat (`+`, `*`, `{n,}`), the repeat is drawn about as many times as that length takes.

### Collections of Distinct Values

A set, and the keys of a dictionary, take as many distinct values as their `min_length` asks for. Such a collection reaches every value its items may take, the bounds and zero included, those a mock avoids coming last. Its values are drawn until it is filled or draws nothing new for long enough, and one that its type cannot fill, such as five distinct integers from 0 to 2, raises `DryRunMockBuildError`.

A set that states no `min_length` holds one item. One asking for several holds the same items on every dry run, but their order may change with the process where they are texts or dates, whose hashes do, so a template should sort such a set rather than read its first item.

---

## One Seed per Mock

Each mock draws from a random generator of its own (`mock_draws.py`), seeded from the place where the mock stands:

- the code of the pipe it is an output of, for any mock but a run's input;
- where that pipe runs in the dry run, `JobMetadata.dry_run_place`: the segments its controllers gave it, such as `step_3` and `item_2` (see [Invocation Paths](./execution-graph-tracing.md#invocation-paths)). A host running steps through `PipelexKernel` has a place per step, numbered in the order it calls them, so a replay making the same calls gets the same mocks;
- its slot, such as the name of an input;
- its concept or its class.

One generator for a whole dry run would not do. Branches run concurrently, mocks are built on several threads and, in a distributed run, in several processes, so the order in which mocks draw varies. The seed is a constant of the code and does not change with a release.

The place is carried by the job's metadata, not read from the trace, so a traced dry run and an untraced one build the same mocks. A live run carries no place.

### How Siblings Differ

Two mocks that held the same number would make a template dividing by their difference fail on every dry run. The steps of a sequence, the branches of a parallel and the items of a batch therefore start their ranks from one shared number, to which each adds its own place among them. What this ensures is limited, since the numbers must stay small and some therefore coincide:

- **The same field of two siblings** holds different numbers where it has no bounds, and different values where it has some, as long as the siblings are fewer than five apart and the field allows five values or more besides zero.
- **Two different fields of two siblings** may hold the same value in a narrow range. Without bounds they may hold the same number only when the siblings are five apart or more: the sixth number of one step may be the first of the step five places later.
- **Mocks under different controllers** may hold the same number, bounded or not, which happens for about one pair in a hundred without bounds.

A template that divides by the difference of two values should therefore test that they differ.

### Rules for a Provider of Mock Values

- **Never call the `random` module.** A provider draws from `MOCK_RANDOM`, or from `MOCK_FAKER` for Faker's values, which read the generator of the mock being built. A test refuses a module of the mock path that imports `random`.
- **Never depend on the order of a set**, which follows Python's string hashes and changes with each process, **nor on the clock**.
- **Take numbers and dates by rank**, through `mock_number` or `temporal_mocks`.
- **Open a scope around a mock built at a new place**: `scoped_mock_draws(...)`, with the pipe's code and its `dry_run_place`, or with `is_run_input=True` for the inputs of a run. Scopes opened inside another keep their own seed and share its ranks.

---

## When a Class Refuses Its Mock

The class of a generated object runs its validators, and one may want the opposite of what a mock gives, such as a `discount` at most the `price` declared before it. `DryRunFactory.build_mock` then builds a few others: first one whose values of each kind decrease in declaration order, then some whose values come in other orders, and at last some whose unbounded numbers are about ten to ten thousand times larger, for a validator wanting a salary of at least 1000. The orders are seeded as well, so a class gets the same mock, or the same refusal, on every dry run. A class that refuses them all raises `DryRunMockBuildError`, which names the remedy: declare `examples` or `mock_format` on the constrained fields.

---

## Generated Mock Value Formats

| Format | Generator | Example Output | Used For |
|--------|-----------|----------------|----------|
| `SNAKE_CASE` | `generate_snake_case_code()` | `mock_abcd` | `domain_code`, `pipe_code`, `the_field_name` |
| `PASCAL_CASE` | `generate_pascal_case_code()` | `MockAbcd` | `concept_code` |
| `CONCEPT_REF` | `generate_concept_ref()` | `mock_abcd.MockCdef` | `concept_ref` field (domain.ConceptCode format) |
| `IGNORE` | Sets field to `Ignore()` | None/default | `default_value`, `structure` fields |
| `DICT_SNAKE_KEY_PASCAL_VALUE` | `generate_dict_snake_key_pascal_value()` | `{mock_abcd: MockCdef}` | a dict of input names to concept codes |
| `DICT_SINGLE_EXTRACT_INPUT` | `generate_dict_single_extract_input()` | `{mock_abcd: "Image"}` | a single-entry dict of an input name to an image or document concept |
| Image URL | `generate_mock_image_url()` | one of `inference.dry_run.image_urls` | `url` of an `ImageContent`, at any depth |
| Document URL | `generate_mock_document_url()` | `data:application/pdf;base64,…` (a blank one-page PDF) | `url` of a `DocumentContent`, at any depth |
| Number | `mock_number()` | `18` | numbers with no examples |
| Date, datetime, time, duration | `temporal_mocks.py` | `2025-01-24` | fields of these types with no examples |
| Text of a pattern | `mock_text()` | `INV-482913` for `^INV-[0-9]{6}$` | text fields stating a `pattern`, a `format` or a length |
| No value | `_no_value()` | `None` | `url`, `size`, `mime_type` and `preview` of a `TextContent`, `MarkdownContent`, `HtmlContent` or `JSONContent`, or of a concept refining one, at any depth |
| Random string | Polyfactory default | `uygNjiAuDMOtZEyibgHw` | All other string fields |

A mocked image or document never carries a random string as its `url`, because `resolve_uri` takes a random string for a local path. A run with a read scope refuses to read a local path, and it checks before the dry-run branch, so a dry run on such a run would otherwise refuse its own mocks: a mocked input, or an image inside a structure a dry model call returned. An `https://` URL and a `data:` URL are read on nobody's leave, so they are what a mock carries. The providers are keyed on the class (`ImageContent`, `DocumentContent` and their subclasses), not on a field annotation, so they apply wherever such a class is nested. They also recognise a copy of either class rebuilt from a JSON schema, by its name and its `url` field: a worker running a dry model call out of process gets only the output's schema, and the nested file classes it rebuilds are no subclasses of the real ones.

A mocked text, Markdown, HTML or JSON content holds its value inline. Such a content holds its value or a URL to it, never both, and polyfactory fills every optional field, so the referenced form's fields are pinned to `None`. A copy of such a class rebuilt from a JSON schema keeps neither its base class nor the validator enforcing that rule, and it is rebuilt under the name the schema gives it: a concept refining `Text`, such as one declared with a description alone, is rebuilt under the concept's own name. So a rebuilt copy is recognised by its fields, never by its name: it declares the value field of a stored-value class (`text`, `inner_html` or `json_obj`) and `url`, `size`, `mime_type` and `preview` beside it as the native class does, under the same descriptions, which the standard pins with the native concept and the schema carries verbatim, and each admitting `None`, so pinning the four fields to `None` is valid for it. A user's structure that names its fields the same way describes them as its own, and keeps the values polyfactory gives it. Only a structure copying the native declarations, descriptions included, is mocked inline, its four reference fields `None`, which it accepts.

### Stand-ins for the texts a method's values point at

A method's values can be references too: a construct that sets the `url` of a `Text` makes one, and the next step's template loads the text at it. In a validation, that step gets a stand-in. `standing_in_for_reads()` (`pipelex/pipe_run/dry_run_read_stand_ins.py`) opens a scope around every dry run a validation makes, the sweep of `BundleValidator`, `dry_run_pipe_in_process` and `dry_run_pipeline`, and holds two texts for it: the text of a mock `Text`, and the JSON of a mock `JSON`, both built as the mocks of declared inputs are. They fill no slot of the method, so each is [seeded](#one-seed-per-mock) from its class alone, and they are the same two texts on every dry run. The scope itself is `pipelex/system/read_stand_ins.py`, and three places look at it:

- **The text loaders** (`pipelex/tools/uri/uri_text.py`), which every reader of a stored value goes through, answer the stand-in for any address: the JSON one when the value is a `JSON`, the text one otherwise; an address that a step reads both ways gives the JSON one to both. A `data:` URL carries its own bytes, so it is decoded as in a run.
- **The read scope's check** (`authorize_uri_read`) has nothing to check for an address a stand-in replaces, so the scope does not change the verdict.
- **The readers below the loaders** (the fetch helper, the storage provider's loads, the readers of local files and tables, and `load_bytes_and_mime_type_from_any_uri`) raise a `PipelexUnexpectedError`. A new reader that reaches one of them during a validation is missing its stand-in, and the fault says so.

The files of the method are outside the scope: the library reads them to load the method, and a step reads one, such as a `PipeDocGen` template, by its path in the method tree, from the trees this process holds (`pipelex/core/method_trees/method_files.py`).

A run in DRY mode on mock inputs, such as `run --dry-run --mock-inputs`, uses the same scope. `prepare_pipe_job` makes its stand-ins before the mocks join the inputs the caller gave, with every string those inputs hold as `given_addresses`, what the file behind an input's address holds not being one of them; the job carries them to the run, as it carries its budget of mock items, and `PipeRun.run` opens the scope from the first step to the delivery. An address among them is read, and held to the read scope, as in any run (`get_read_stand_ins_for`, `reading_if_given`); the others get a stand-in, and the run's own output is given its stand-ins before the run returns, so rendering it shows them. The run keeps its large values in memory, since a value read back by its address would get a stand-in too.

The scope is a `ContextVar`: the tasks and threads of the dry run see it, and a run working in the same process at the same time does not. The dry runs of a validation use local execution primitives, so they work inside it. Their jobs carry the read scope the host gave the validation.

---

## Declaring MockFormat on Fields

The `DryRunFactory` auto-detects format constraints from Pydantic `Field` definitions using the `mock_format` key in `json_schema_extra`:

```python
from pydantic import Field
from pipelex.cogt.content_generation.dry_run_factory import MockFormat


class FieldDefinition(StructuredContent):
    # Snake case field
    the_field_name: str = Field(description="Field name. Must be snake_case.", json_schema_extra={"mock_format": MockFormat.SNAKE_CASE})

    # Concept reference field (domain.ConceptCode format)
    concept_ref: str | None = Field(
        default=None,
        description="For type='concept', the concept reference.",
        json_schema_extra={"mock_format": MockFormat.CONCEPT_REF},
    )

    # Field to ignore during mock generation (use default/None)
    default_value: Any | None = Field(default=None, json_schema_extra={"mock_format": MockFormat.IGNORE})
```

---

## Using Field Examples for Enum-like Values

For fields that should pick from a set of valid values (like enum members or known strings), use the `examples` parameter. The mock takes one of them, drawn from its own seed, so the same one on every dry run:

```python
class Ticket(StructuredContent):
    # Refines should be one of the native concepts
    refines: str | None = Field(
        default=None,
        examples=["Text", "Image", "Document", "TextAndImages", "Number", "Page"],
    )

    # Status should be a valid TicketStatus value
    status: TicketStatus | str | None = Field(
        default=None,
        description="Where the ticket stands",
        examples=list(TicketStatus),  # The mock takes one of these
    )
```

---

## Cross-Field Dependencies with PostGenerated

For fields that depend on values generated for other fields, use Polyfactory's `PostGenerated` directive. The factory automatically handles the `main_pipe` field which must reference a key from the generated `pipe` dict:

```python
# Inside DryRunFactory.make_dry_run_factory():
if "main_pipe" in object_class.model_fields and "pipe" in object_class.model_fields:
    class_attrs["main_pipe"] = PostGenerated(cls._main_pipe_from_pipe_dict)
```

The callback receives all previously generated values and can compute the dependent field:

```python
@staticmethod
def _main_pipe_from_pipe_dict(_field_name: str, values: dict[str, Any]) -> str:
    pipe_dict: dict[str, Any] | None = values.get("pipe")
    if pipe_dict and len(pipe_dict) > 0:
        pipe_keys: list[str] = list(pipe_dict.keys())
        return MOCK_RANDOM.choice(pipe_keys)
    # Fallback to a mock value if pipe dict is empty/not available
    return "mock_" + "".join(MOCK_RANDOM.choices(string.ascii_lowercase, k=4))
```

---

## Implementation Details

### Mock Input Generation

When `WorkingMemoryFactory.make_mock_inputs()` creates mock working memory:

```python
@classmethod
def make_mock_content(cls, typed_named_stuff_spec: TypedNamedStuffSpec) -> StuffContent:
    mock_factory = DryRunFactory.make_dry_run_factory(
        object_class=typed_named_stuff_spec.structure_class,
        snake_case_field_names=SNAKE_CASE_FIELD_NAMES,
        pascal_case_field_names=PASCAL_CASE_FIELD_NAMES,
    )
    return DryRunFactory.build_mock(mock_factory, factory_use_construct=True)
```

The `factory_use_construct=True` flag bypasses `field_validator` and `model_validator` during object creation, preventing validation errors from generated nested values.

### LLM Output Generation

When the dry LLM leaf (`dry_llm_gen_object` in `dry_mock.py`) generates mock outputs, it resolves the output class exactly the way the live leaf does — via `resolve_object_class` — then builds via `build_mock_object()`:

```python
item_class = resolve_object_class(object_assignment=..., object_class=...)
with scoped_mock_draws(pipe_code=..., dry_run_place=..., slot="a generated object", type_name=...):
    return build_mock_object(item_class)
```

`object_class` is the caller's live class when there is one (the in-process case), and `None` when only the serialized assignment is in hand (the distributed-worker case), in which case the class is rebuilt from the assignment's JSON schema. Keeping the two run modes on one resolution matters: if only the live leaf used the real class, the mock would be built against a *weaker* class than the one the provider is constrained by — the mock would be less faithful than the thing it mocks.

No explicit field constraints are passed — the factory auto-detects `MockFormat` from field definitions. On the rebuilt-class path, `json_schema_extra` hints and custom validators are dropped by the schema round-trip: classes with exotic format constraints should declare `examples` / `mock_format`, otherwise re-validation against the original class raises a typed `DryRunObjectFidelityError`. On the live-class path those invariants are present at build time instead, so a class that refuses its mock is given a few others, and an unsatisfiable one surfaces as a typed `DryRunMockBuildError` naming the same remedy. On a rebuilt class no validator is there to refuse the mock, so no other is tried. A rebuilt class also holds a datetime as a text of the `date-time` format, whose mock is always the same sample, so two datetimes of one structure are equal there while they increase on the live-class path.

### PipeCompose Resolution

`StructuredContentComposer.compose()` does **not** generate mocks. Instead, it resolves field values from working memory and validates the result:

```python
async def compose(self) -> StuffContent:
    field_values = await self._resolve_all_fields()
    try:
        return self.output_class.model_validate(field_values)
    except ValidationError as exc:
        formatted_error = format_pydantic_validation_error(exc)
        msg = f"Cannot validate {self.output_class.__name__}: {formatted_error}"
        raise StructuredContentComposerValidationError(msg) from exc
```

In dry run mode, the working memory already contains properly formatted mock values (generated by `WorkingMemoryFactory`), so validation typically succeeds.

A `from` path the mock values cannot follow fails the dry run: the refusal, `method.field_path_unresolved`, names the path, the segment that could not be followed and the fields declared there. This includes a key or a field that nothing declares, on an `Anything`, a `Dynamic`, a `JSON` or a `dict` field, since a mock cannot be expected to hold it. A live run whose data holds that key or field does follow the path. The reverse can happen too: an `Anything` is mocked as a text, so a path reading its `text` passes validation, and fails in a live run given a number.

---

## Behavior Matrix

| Scenario | Format Constraints | Validators Bypassed |
|----------|-------------------|---------------------|
| `WorkingMemoryFactory.make_mock_content()` | Yes (from `json_schema_extra` + explicit params) | Yes (`factory_use_construct`) |
| `dry_llm_gen_object()` (cogt leaf) | Yes (from `json_schema_extra` surviving the schema round-trip) | No (validators run; a refused mock is built again a few times, then raises a typed `DryRunMockBuildError`) |
| `StructuredContentComposer.compose()` | N/A (uses resolved values) | No (validates) |

---

## Extending Field Constraints

### Adding a New MockFormat Value

1. **Add to the MockFormat enum** in `dry_run_factory.py`:

    ```python
    class MockFormat(StrEnum):
        ...
        KEBAB_CASE = "kebab_case"
    ```

2. **Add a generator method**:

    ```python
    @classmethod
    def generate_kebab_case_code(cls) -> str:
        suffix = "".join(MOCK_RANDOM.choices(string.ascii_lowercase, k=4))
        return f"mock-{suffix}"
    ```

3. **Handle the format in `make_dry_run_factory()`**:

    ```python
    for field_name in detected_formats[MockFormat.KEBAB_CASE]:
        if field_name in object_class.model_fields:
            class_attrs[field_name] = Use(cls.generate_kebab_case_code)
    ```

### Using the New Format on Fields

```python
class MyStructure(StructuredContent):
    my_kebab_field: str = Field(description="A kebab-case identifier", json_schema_extra={"mock_format": MockFormat.KEBAB_CASE})
```

!!! warning "Field name matching is exact"
    The field name must exactly match a key in `object_class.model_fields`. No glob patterns or inheritance traversal.

---

## File Reference

| File | Purpose |
|------|---------|
| `pipelex/cogt/content_generation/dry_run_factory.py` | `DryRunFactory` class with `MockFormat` enum and generators |
| `pipelex/cogt/content_generation/mock_draws.py` | The seed of each mock, its generators `MOCK_RANDOM` and `MOCK_FAKER`, and the ranks of its values |
| `pipelex/cogt/content_generation/contract_fact_mocks.py` | Numbers and texts honouring bounds, patterns, formats and lengths |
| `pipelex/cogt/content_generation/temporal_mocks.py` | Dates, datetimes, times and durations |
| `pipelex/cogt/content_generation/dry_mock.py` | Leaf-level dry/mock helpers (`dry_llm_gen_*`, `build_mock_object`) |
| `pipelex/core/memory/working_memory_factory.py` | `WorkingMemoryFactory.make_mock_content()` with field constraints |
| `pipelex/pipe_operators/compose/structured_content_composer.py` | Composes `StructuredContent` from working memory (no mocks) |
| `pipelex/pipeline/dry_run_pipeline.py` | `dry_run_pipeline()` orchestration |
| `pipelex/pipe_run/dry_run_in_process.py` | `dry_run_pipe_in_process()` — the in-process, never-dispatching twin |

---

## Next Steps

- [Architecture Overview](./architecture-overview.md) — Understand the two-layer design
- [Test Profile Configuration](./test-profile-configuration.md) — Configure model sets for testing
