---
title: "Content Generation Across Boundaries"
description: "How Pipelex serializes dynamic Pydantic models and large binary content across a worker boundary — JSON schema propagation, the class rebuilt from data, and storage-based payload offloading — independent of the host runtime."
---

# Content Generation Across Boundaries

This page is for contributors working on Pipelex internals. For the capability overview, see the user-facing [Distributed Execution](../distributed-execution/index.md) page instead.

When content generation (LLM structured output, image generation, PDF extraction, web search, judgment) runs on a separate worker process, two serialization problems appear that single-process execution never faces. This page covers them backend-neutrally — the mechanisms live in open core and are the same regardless of which host runtime carries the payload. The concrete activity dispatch is a [commercial platform capability](https://pipelex.com/products#durable-execution); each backend (Temporal, Mistral Workflows) realizes it in its own plugin.

!!! note "Every inference leaf goes through the same seam"
    All inference operators dispatch their leaf call through the swappable `ContentGenerator` abstraction (`pipelex/cogt/content_generation/content_generator.py`): direct inline, or — on a host runtime — wrapped as an activity by the runtime's in-workflow content generator. The backend choice is independent of the run mode: under `run_mode=DRY` the chosen backend still dispatches and the leaf mocks inside it. Wrapping the leaf as a host-runtime activity is what makes it replay-safe (the result is recorded in the run's history) and lets a leaf failure cross the worker boundary as a classified error, instead of re-executing on every replay and hanging the submitter with an unclassified fault.

---

## The two serialization challenges

| Challenge | Trigger | Root cause | Solution |
|-----------|---------|------------|----------|
| **Dynamic class propagation** | LLM structured output (`PipeLLM` with object concept) | The submitter creates a Pydantic model at runtime from `.mthds` concept definitions; the worker process has no such class | Embed the JSON schema in the assignment, rebuild the class on the worker with `create_model`, and carry the generated object back as plain data |
| **Large payload management** | Image generation (`PipeImgGen`), PDF extraction (`PipeExtract`), LLM text (`PipeLLM`), `PipeFunc` | Binary data (base64 images, rendered pages) and large texts exceed a host runtime's payload limit (Temporal's is ~2 MB) | Activities store binary data and texts past the inline threshold to external storage, return lightweight URI references |

---

## Dynamic class propagation

### Schema embedding

When a pipe produces structured output, the caller captures the Pydantic model's JSON schema into the assignment — a serializable argument that carries everything the worker needs:

```python
class ObjectAssignment(BaseModel):
    object_class_name: str
    object_class_schema: dict[str, Any]
    llm_assignment_for_object: LLMAssignment

    @staticmethod
    def make_for_class(
        object_class: type[BaseModel],
        llm_assignment: LLMAssignment,
    ) -> "ObjectAssignment":
        return ObjectAssignment(
            object_class_name=object_class.__name__,
            object_class_schema=object_class.model_json_schema(),
            llm_assignment_for_object=llm_assignment,
        )
```

The schema is a plain `dict` — fully serializable, inspectable on the wire, and self-contained. No class reference crosses the process boundary.

### Schema-to-model reconstruction

Reconstruction is the *boundary* answer, and only that. An in-process run never walks it: `ContentGenerator` passes the caller's live class down beside the assignment, and `resolve_object_class` (`pipelex/cogt/content_generation/object_class_resolution.py`) uses it as-is. That matters because a schema cannot carry everything a class enforces — a custom validator has no JSON schema — so in-process the provider would otherwise be constrained by a weaker contract than the author wrote, for no reason. On a worker there is no choice: the class genuinely cannot travel, so the rebuild below is the right answer there.

On the worker, `SchemaToModelFactory.make_from_json_schema(schema, *, class_name)` (`pipelex/cogt/content_generation/schema_to_model_factory.py`) rebuilds a live Pydantic class from the embedded schema with `pydantic.create_model`, from the schema's data alone: no Python source is generated and nothing is executed. The rebuild is faithful, which the unit tests assert over the structure classes and the native content classes: the rebuilt class's `model_json_schema()` is the schema it was rebuilt from, so the provider on a worker is constrained exactly as in process. A `Literal` field holds its value, the numeric and length constraints survive, a default is validated into its field's type once every class is built, so a nested model's default holds the rebuilt model and a set's default, which the schema writes sorted, holds a set, and it is kept wherever pydantic writes it into the schema exactly as the schema wrote it, while a default that validates into an equal copy of itself is left as written, so a class of plain defaults is built once, and a default its own field refuses is kept as written, as the original class, which never validates its defaults, keeps it, an enumeration in `$defs` becomes an `Enum` class whose members equal their values, each definition's class is named after its `$defs` key with its title set apart, so two definitions sharing a title keep their keys, and a recursive model resolves through forward references the builder names itself.

The builder accepts exactly the subset of JSON Schema that pydantic's `model_json_schema()` emits for the classes Pipelex builds and ships: objects and their `$defs` with local references, unions through `anyOf` (`null` included), discriminated unions through a `oneOf` of references with its `discriminator`, a single-member `allOf`, string, integer and boolean `enum` and `const` values, the scalar types with the formats `date`, `time`, `duration`, `uuid1`, `uuid3`, `uuid4`, `uuid5` and `binary` (with its length), a text stating a `pattern` or one of the standard's text formats (`email`, `uri`, `date-time`, `uuid`, `hostname`, `ipv4`, `ipv6`), the number-or-digits pair pydantic writes for a `Decimal`, with its digits and bounds, arrays (a set when `uniqueItems`, a tuple when `prefixItems` fix their length), dictionaries through `additionalProperties`, with `minProperties` and `maxProperties` and with `Literal` keys when `propertyNames` is a string `enum` or `const`, defaults, examples, `deprecated`, a `title` or `examples` on any type, such as a list's item type or the arm of a field that may hold nothing, the dry-run mock factory's `mock_format` hint, and the numeric and length constraints. The module docstring lists the subset in full. A text stating a pattern or a format rebuilds as the projection builds a text field stating them: a `str`, kept as written, its pattern and format asserted by a validator with the standard's judgment and restated in the schema, its facts in its metadata so the dry run's mock factory honours them. The pattern is searched with the engine the projection searches it with, so a look-ahead or a back-reference, which pydantic's own `pattern` cannot compile, rebuilds, while a pattern only pydantic's engine reads, such as `\p{L}`, which a Python class may write, is still searched by pydantic; no format needs `email-validator`. The dry run's mock of a rebuilt class fills a list, a set, a tuple or a dictionary of such texts with items that honour their facts, as for the rebuilt `list[datetime]` or `list[UUID]` of a Python class. pydantic writes the same schema for a `datetime`, a `UUID` and a URL as for a text stating `date-time`, `uuid` or `uri`, so the rebuilt text also keeps a value the Python type accepts, such as a date-time with no offset, and the caller's class decides when it validates the object on the way back. Anything else — an unknown keyword such as an `x-…` extension, a reference outside the schema, an inline object, typed extra properties on an object, an unknown format such as a secret string's `password`, a path or pydantic's `IPvAnyAddress`, or a JSON string's `contentMediaType` — is refused as `UnsupportedSchemaError`, coded `runtime.unexpected`, and the step fails: the schema always comes from a Pipelex class, so a shape outside the subset is a defect to fix in the builder, never the method author's.

The builder also guards itself, because the schema crosses a process boundary:

- a cap on the number of nodes and on the nesting depth, checked before anything is read, and a cap on how many definitions references may chain into one another, which counts the definitions entered and not the nodes between them and bounds the builder's own recursion; pydantic recurses through chained classes too, as it builds them and writes their schema, and may exhaust Python's recursion before that cap is met, so a `RecursionError` while building is refused as a schema nesting too deep to rebuild, as the backstop;
- a property must not shadow pydantic's own `model_…` API; pydantic v1's deprecated method names, such as `copy`, `json` or `schema`, are accepted as field names, as a concept structure accepts them, and a property no field can be named after, a Python keyword, a name that is no identifier or an underscore-led one, such as an alias `from`, `first-name`, `@type` or `_id`, becomes a field the builder names itself, `field_<n>` numbered past the object's other properties, with the property as its alias;
- types come from a fixed table and from the classes the builder made from the schema's own `$defs`, never from a module, an attribute or the class registry a title names, so every class it returns is a new one in the `builtins` module;
- a forward reference is an underscore-led alias the builder chose, so no text the schema holds is ever evaluated.

The description of each object survives too: pydantic writes `inspect.cleandoc(__doc__)` as the schema's `description`, so the builder sets `__doc__` to a value that `cleandoc` reads back as the original description, indented first lines included.

A property the schema shows as optional with no default belonged to a field with a default factory, which a schema cannot describe. Its rebuilt field holds a private marker while the input leaves it out, and pydantic's `exclude_if` leaves the field out of every dump, the worker's encoding of a generation and a dry run's mock included, so the original class runs its own factory when the caller validates the object: an omitted nested model comes back as the model its factory builds, and a constrained list as the list its factory returns, not as an empty value the constraint refuses.

Rebuilt classes are cached by the SHA-256 of the schema and the class name, which names a root that carries no title, in a bounded LRU cache guarded by a single lock held across the whole check-then-build sequence, not double-check locking: the lock is acquired once, the cache is checked, and — on a miss — the class is built before the lock is released. This kills same-schema thundering herds (concurrent first misses each paying a full rebuild) at the cost of serializing cache hits on other schemas behind any in-flight miss, an acceptable trade-off given real workloads use a small bounded set of distinct schemas cached for the process lifetime. The size and depth check walks the schema only on a miss, so a cache hit costs the key's hash and nothing more.

### Nothing carries Python source across the boundary

The class rebuilt on a worker never crosses the boundary itself. An object generation encodes as plain JSON data (`LLMObjectGeneration.__json_encode__` in `pipelex/cogt/llm/llm_generation.py`) and decodes on the far side with each object as a `GeneratedObjectData`, which the workflow side validates into the output class it holds; a structured search returns a `dict`. No payload describes a class with Python source, and a host runtime's data converter writes none and refuses a payload that carries one (Pipelex's Temporal backend refuses the `kajson_class_source` metadata key).

### The type bridge

The class reconstructed on the worker is a structural match to the original, but a different Python class in memory — so `isinstance()` checks would fail. The caller bridges the gap with a `model_validate` round-trip, in `revalidate_leaf_object` (`pipelex/cogt/content_generation/object_revalidation.py`):

```python
if isinstance(raw_obj, object_class):
    return raw_obj
return object_class.model_validate(raw_obj.model_dump(mode=dump_mode, serialize_as_any=True, by_alias=True))
```

`model_dump(serialize_as_any=True)` produces a plain dict from the reconstructed object, and `model_validate()` rebuilds it as a proper instance of the original class, restoring type safety for downstream code.

`by_alias=True` keys that dict on the schema's property names. `model_json_schema()` emits **by alias**, so the schema's property names are what the original class accepts on the way back in, and the reconstructed class names each field after its property, or, where the property cannot name a field, keeps it as the alias of a field it names itself, so the dump speaks the schema's names whichever class the object came from.

The short-circuit is what makes this a *boundary* conversion rather than a step on every path. In-process the leaf already worked from the caller's class, so the object is already one — note `isinstance`, not `type(...) is`: a provider library typically returns a *subclass* of the response model, not the class itself. Converting it anyway would run the caller's validators a second time on data they already normalized, which corrupts the output of any validator that transforms rather than merely rejects. A reconstructed class is never a subclass of the original, so the boundary path falls through to the conversion as before.

The helper is public so that both implementations of `ContentGeneratorProtocol` can share it — the in-process generator, which uses it today, and a host runtime's workflow arm, which still carries its own copy and adopts the shared one on its next release. The point of the single home is that the conversion, the short-circuit and the typed dry-run fidelity error stop being two copies that only agree until someone edits one. `dump_mode` is the one thing the two boundaries differ on: an object that crossed a payload boundary needs `mode="json"`, because some field types only round-trip cleanly through their json form.

### Structured web search reuses the same mechanism

Structured web search (`PipeSearch` with a non-text output concept) faces the identical dynamic-class problem and splits the same way, with one twist: the boundary arm must keep the *result* serializable too.

- **At the boundary**, `SearchObjectAssignment` mirrors `ObjectAssignment` — it ships `output_class_name` + `output_class_schema` alongside the `SearchAssignment`, the activity reconstructs a throwaway class to drive the provider call, and `search_gen_structured` returns the **raw result dict**. The submitter re-validates that dict against the original output class — a pure, deterministic step that keeps the dynamic class on the submitter side and never ships it across the boundary.
- **In-process**, `search_gen_structured_object` takes the caller's class, hands it to the provider unchanged, and returns an instance of it. The validation happens once, at the leaf, next to the provider. Returning the instance rather than a dump of it is what keeps it once: the search leaf has no object to short-circuit on if its result has already become a dict.

The sourced-answer path (`make_search_sourced_answer`) has no dynamic class at all: it returns a `SearchResultContent`, a native serializable model.

### Judgments need neither mechanism

A judgment's leaf, `judgment_gen_answers`, has one entry point where search has three, because nothing about it is dynamic. Its `JudgmentAssignment` carries the state as a JSON object, the image and document inputs as prompt files keyed by input name, which cross the boundary as an LLM prompt's files do, the questions as the family's own discriminated models and the resolved `JudgmentSetting`; its result is a map of answers that are plain models of the same package. No caller class travels down and no schema is shipped, so the in-process arm and the boundary arm would be the same function, and there is nothing to split.

### Reading a spreadsheet needs no model and no class

A `PipeStructure` step whose input is a `Document` reads one table of the file into records with no model, but the read is still a leaf, `read_table` on the content generator (`pipelex/cogt/content_generation/table_read_generate.py`), because it reads storage, which workflow code may not do. Its `TableReadAssignment` carries the document's URL, its declared media type and name, the row concept's field names, the row field and the step's `table_selector`, a `TableSelector` of plain data naming the Excel Table or named range to read (`table`), or the range on a sheet (`sheet_range`, its `sheet` and `header_row`), or neither for the workbook's only Table; its result, `TableRecords`, is plain data: each row's position, its label and its cells keyed by field, each cell tagged with the kind of value it holds (`text`, `integer`, `number`, `boolean`, `date` or `datetime`, or null when empty), so a JSON payload converter carries every cell exactly: a text that looks like a number or a date, such as a zip code or an ID, stays a text. No class crosses the boundary in either direction: the step binds the records to its row concept, converting each value by the standard's rules, in the process that runs the step. A content generator that does not implement the leaf, as a host runtime's that predates it, inherits the protocol's default, which refuses as `runtime.misconfigured`; the leaf is part of plugin API 11, and took the selector in place of the Table's name, `table_name`, in plugin API 14, so a content generator written against 13 is refused when its plugin is discovered.

### Transcription and speech carry plain data both ways

`PipeTranscribe` and `PipeSpeechGen` each call one leaf, and neither ships a class. `make_transcript` takes a `TranscriptionAssignment`, which carries the recording as an `Audio` pointing at its file, what the step asks of the transcript (language, vocabulary, speakers) and the resolved `TranscriptionSetting`, and returns a `TranscriptContent`, a plain native model; the step shapes it into its output in the process that runs it. `make_speech_audio` takes a `SpeechGenAssignment`, which carries the text exactly as the model is given it, how it is spoken and the resolved `SpeechGenSetting`; the step renders the text before the call, and the leaf generates the speech, stores it and returns the `Audio` pointing at the stored file, so the audio's bytes never cross the boundary. The leaf authorizes the recording's own URL against the run's read scope, never the public link its storage provider signed for it. Both leaves joined the protocol with default bodies that refuse as `runtime.misconfigured`, and became reachable in plugin API 15, so a content generator written against 14 is refused when its plugin is discovered rather than at its first audio step.

A third leaf, `make_readable_audio`, serves both steps when the runtime has an audio converter: it takes an `AudioConversionAssignment`, which carries the recording as an `Audio`, its format, the `AudioTarget` to convert it into, or none to measure its length, and why it is converted, and returns a `ReadableAudio` whose `Audio` points at the conversion kept in storage, or at the original with its measured length, so no recording's bytes cross the boundary either way (`pipelex/cogt/content_generation/audio_conversion_generate.py`, [Audio Conversion](../features/audio-conversion.md)). Its default body refuses as `runtime.misconfigured`, which only a deployment with an audio converter reaches, so it needs no plugin API version of its own.

---

## Large payload management

### The payload size constraint

A host runtime's payload has a practical size limit (Temporal's is around 2 MB). A single generated image can exceed it in base64; PDF extraction produces multiple page images. Sending raw binary through the runtime would fail conversion or degrade the run history.

### The store-then-reference pattern

Activities handle the full binary lifecycle internally — generate, store, return a lightweight reference. The storing is open-core: `GeneratedContentFactory` (`pipelex/cogt/content_generation/generated_content_factory.py`) uploads binary data via the configured `StorageProviderAbstract` (S3, local filesystem, …) and returns `ImageContent` or `PageContent` — Pydantic models carrying URIs, MIME types, and metadata, but never raw bytes. A host runtime's activity simply wraps that helper:

```python
async def generate_and_store_images(img_gen_assignment):
    """Large binary (base64/bytes) is stored inside the activity and never
    crosses the runtime boundary — only URLs come back."""
    factory = GeneratedContentFactory(storage_provider=get_storage_provider())
    return await img_gen_image_list_and_store(
        img_gen_assignment=img_gen_assignment,
        generated_content_factory=factory,
    )
```

Each object is stored under `{storage_scope}/generated/<filename>`, the filename rendered from the storage method's `uri_format` (`{hash}.{extension}` by default). The extension follows the MIME type the object is stored under, so the key and the stored content type always agree: `jpg` for `image/jpeg`, `svg` for `image/svg+xml`, and `bin` for a type with no extension of its own. The `{hash}` is the first 16 hexadecimal digits of the bytes' SHA-256, and the write carries the whole digest, so S3 checks the body against it and keeps it beside the object, where a `HeadObject` with `ChecksumMode=ENABLED` reads it (see [Checksums](storage-provider-plugins.md#checksums)). A document a `PipeDocGen` step prints is stored under `{storage_scope}/generated/<hash>/<filename>` instead, so that every download carries its readable name, and that name is held to the grammar every `pipelex-storage://` reader accepts, the hosted platform's included: a stem of `[A-Za-z0-9_-]`, one dot and an alphanumeric extension (`path_safe_file_name` in `pipelex/tools/storage/storage_file_name.py`). A name holding a letter outside ASCII or an inner dot stores without complaint and is then refused by such a reader, so the file could never be downloaded.

!!! info "What crosses the boundary"
    `ImageContent` carries `url` (storage URI), `public_url`, `mime_type`, paired `width`/`height`, and `caption` — but never raw bytes. The `url` can be an S3 URI, HTTP URL, or local file path depending on storage configuration.

What gets stored vs. what crosses the boundary, by content type:

| Content type | What gets stored | What crosses the boundary |
|-------------|-----------------|----------------------------|
| Generated image | Base64/bytes → storage via `GeneratedContentFactory` | `list[ImageContent]` with URIs |
| Extracted pages | Extracted page images → storage | `list[PageContent]` with URI references |
| Rendered page views | PDF page renders → storage | `list[ImageContent]` with URIs |
| PDF of an Office file | The converted PDF → storage, beside its source or under the run's storage scope, with its metadata | `ReadablePdf`: the PDF's URI, whether it was kept or made, the converter and its version, the page count |
| LLM text | The text, when it is past `inline_text_max_bytes` | `TextContent` or `MarkdownContent`, inline or as its reference |
| LLM object | Nothing (JSON is small) | The generation as plain JSON data, re-validated against the output class on the submitter |
| Search sourced answer | Nothing (answer + source refs are small) | `SearchResultContent` (answer + `DocumentContent` sources) |
| Search structured | Nothing (JSON is small) | Raw `dict`, re-validated against the output class on the submitter |
| Judgment answers | Nothing (verdicts are small) | `dict[str, JudgmentAnswer]` keyed as the questions were |

The traffic also runs the other way, and no file of the method rides it. A run's `LibraryCrate` names the method tree each pipe's bundle belongs to by the tree's digest, and the bundle by its tree path (`TreeBundleRef`), and a `PipeDocGen` step names its template file the same way (`MethodFileRef`): the crate carries no file's bytes, no listing and no path of the host that assembled it. The bundles loaded from content strings sit at the root of the tree of the files submitted with them, a tree the library assembles in memory and names by digest like any other. A leaf that uses a method file reads it where IO is allowed, through one seam, the method file store (`MethodFileStoreProtocol` in `pipelex/core/method_trees/method_file_store.py`, read through `pipelex/core/method_trees/method_files.py`): it reads the tree's listing by the tree's digest, checks the listing against the digest, then reads each file it needs by its SHA-256, checks the bytes against the listing, and passes the run's read scope with every read. The runtime hub holds the store (`get_method_file_store`). Unclaimed, it is the local one, `LOCAL_METHOD_FILES`, which serves the trees this process's libraries hold while they hold them, from the disk they were listed from or from the bytes submitted with a request; a host whose activities run apart from the process that loaded the method claims `HubSlot.METHOD_FILE_STORE` for its own, such as a blob store the runner filled before it dispatched the run.

Two leaves read through it. The print stage of a `PipeDocGen` step reads its template file: the compose stage, which may run in a workflow, names the file in the step's `DocumentComposition`, with what an HTML template renders with (`TemplateRenderContext`): the stuffs the step's inputs name, the only ones its template may read, dumped for transport, the concepts and domains of the run's crate with none of its pipes, the crate's fingerprint, and the run's runtime parameters. The composition crosses into the print activity's payload, so it carries neither the run's pipes nor data the step does not read. The print renders it with the interpreter's template file stage (`pipelex/pipe_operators/doc_gen/template_file_stage.py`, installed on the runtime hub when the interpreter boots), which types the data again in the run's own library when this process holds it, and otherwise in a library loaded from the concepts alone, which the process keeps, by the concepts' fingerprint, for the prints that follow (`ConceptsLibraryCache` in `pipelex/libraries/concepts_libraries.py`, which an LLM prompt's leaf shares), then prints. At a dry print, the HTML template is rendered too, and an office template is handed to its engine's template checker, whose findings the stage reports. And an out-of-process `PipeFunc` call names its step's tree by digest (`PipeFuncExecutionRequest.tree_digest`), and whoever runs it reads the files of the tree but its bundles (`read_pipe_func_call_files`) and writes them where the function imports them. A run records both identities of the method it ran in its `RunMetadata`: the digest of the tree its pipe belongs to, which changes with any byte of the method, and the crate's fingerprint, which changes only with the meaning of its concepts and pipes.

Each host-runtime plugin dispatches these through its own activities and queue routing; for the Temporal realization (the `act_*` activity set, per-activity task queues), see our Temporal plugin's own docs.

### Large texts are stored where they are produced

A `Text`, `Markdown`, `Html` or `JSON` value past `[runtime.storage] inline_text_max_bytes` (4096 bytes by default, measured on the UTF-8 text a value is stored as, a JSON object's serialized form) is stored by the code that holds it where IO is allowed, and travels from then on as its reference, its `url` with its `size`, `mime_type` and a `preview` of its first 300 characters. Three places store, all through `store_value_if_large` and `store_large_values` (`pipelex/core/stuffs/stored_value_storer.py`):

- **Run setup** stores the run's inputs, in `prepare_file_inputs` (`pipelex/pipeline/input_normalizer.py`), under the same `is_normalize_data_urls_to_storage` switch that uploads data URLs and local files. A text input the caller gives as a URL is not copied: it is authorized against the run's read scope at intake, which refuses a storage key another tenant owns before any step runs, and is read where a step reads it.
- **The content-generation leaves** store what they generate, through `GeneratedContentFactory.make_text_content`: `make_llm_text` returns a `TextContent`, or a `MarkdownContent` when the operator asks for `text/markdown` through `output_mime_type`, and the texts of the pages an extraction returns are stored together after it, their writes overlapping a bounded number at a time.
- **A PipeFunc's executor** loads every stored value of the memory before the function runs, since a function reads its memory synchronously, and stores the large values the function returned once it has. A sandbox reaches no storage, so the host that dispatches a call to one does both on its side of the boundary, with two helpers of `pipelex/pipe_operators/func/pipe_func_execution_transport.py`: `inline_stored_values_for_sandbox(request=…)` loads every stored value the request's memory holds, under the run's read scope, and returns the request with them inline, which goes to the sandbox by upload and never through a workflow's history; and `store_large_values_of_sandbox_response(request=…, response=…)` stores the large values of the output the sandbox returned under the run's storage scope and returns the response holding the output alone, so it crosses back as its reference. A host that dispatches to a sandbox calls the first before the sandbox runs and the second after it returns, in the activity running the call.

Every value is stored under `{storage_scope}/{leaf}/{hash}/value.{extension}`: the leaf is `generated` for what the run produced and `assets` for what it received, so both lie under the run's storage scope, the hash is the first 16 hexadecimal digits of the stored bytes' SHA-256, which the write carries whole, and the extension is the content's (`txt`, `md`, `html`, `json`), so the key's last segment is a filename every `pipelex-storage://` reader accepts. A dry run stores nothing, and nothing is ever stored under `DRY_RUN_STORAGE_SCOPE`. The content turns into its reference in place, keeping its value loaded, so a reader in the same process reads it without loading it again, while every dump of it, the one that crosses an activity boundary included, is the reference alone.

Workflow code never stores, so a `PipeCompose` output, which is assembled in the step, stays inline. A search's answer and a judgment's verdicts stay inline too, being plain strings. The `Text` fields of a structured output stay inline by design for now: structured generation runs in a leaf, which could store them, but this step stores only the leaves' text outputs, the pages of an extraction and a function's output.

Reading a stored value back is bounded the same way as every read of a URL: `load_text_from_any_uri` (`pipelex/tools/uri/uri_text.py`) reads through the shared URI loader (`pipelex/tools/uri/uri_bytes.py`), which sizes a stored object, a local file or a data URL before reading it and refuses one past the reader's cap, here `[runtime.network] max_fetch_bytes`, with `input.too_large`, and a text whose bytes are not UTF-8, or a JSON value that is not an object, is the caller's `input.file_unreadable`, naming the input the value belongs to. The loaders read a bounded number of values at a time (`MAX_CONCURRENT_URI_READS`), and so do the leaves that prepare a prompt's images and documents.

### What a leaf may read: the read scope

A reference is only as safe as whoever reads it. A value can carry any URL its method chose — a `PipeCompose` construct that assembles one from plain text, a model's structured output, a function's result — and the next leaf reads it: a `pipelex-storage://` key with the process's own storage credentials, or a bare path or `file://` URI from the worker's disk. On a host serving many tenants that is a read of another tenant's file, so `RunMetadata` carries a second host-supplied prefix beside `storage_scope`: the **read scope**.

On a run whose read scope is set, a storage key is read only when it lies under the read scope, compared segment by segment, with no empty, `.` or `..` segment; a local path is never read; `https://` and `data:` URLs are untouched. The storage scope must lie under the read scope, since a run reads its own outputs back, and a mismatch is refused when the metadata is built. A run whose read scope is `None` (a laptop, a single-tenant server) reads exactly as before.

The check runs in the leaves, because both orchestration modes call the same leaves and every read of a value's URL happens while one of them handles an assignment. Each assignment declares the URLs it will read through `referenced_uris()` — the prompt's images and documents given by URI, an image generation's input images, the image or document to extract, the document to render as page views, the Office file to convert to PDF, the spreadsheet to read a table from — and the leaf authorizes them as its first statement, before the dry-run branch and before any worker is built. A dry run therefore refuses the same method a live run would, and the check performs no IO. The input seam applies the same rule to what it reads itself: a table given as a CSV input, and a file the normalization would upload or link. A refused read raises `UriReadRefusedError`, answered as a 422 with the code `security.input_url_refused`, or `security.method_url_refused` where the reader knows the method named the URL, which names where the URL sat and never quotes it. A unit test walks every assignment model's fields for URL-shaped ones, so a new assignment or a new field that carries a URL fails until its `referenced_uris()` declares it.

The read scope leaves `https://` URLs alone because they are not the process's to scope: they are fetched over the network, and the network fetch has its own guard. Every leaf that needs the bytes behind a URL — prompt images and documents for a provider that does not take URLs, the document an extractor reads, the PDF rendered as page views, a generated image a provider returned as a link — goes through one fetch helper, and that helper connects through `SsrfGuardedTransport` unless `[runtime.network] is_fetch_ssrf_guard_enabled` is off. The transport resolves the host when each connection opens, on the first request and on every redirect hop to a new origin, refuses a name that resolves to any private, loopback, link-local or metadata address, and dials the address it vetted. A refusal raises `SsrfBlockedError`, a security error that no leaf's download fallback absorbs, so the pipe fails; its code is `security.input_url_refused` unless the reader knows the method or a provider's answer named the URL (`security.method_url_refused`, `security.provider_url_refused`). The guard connects directly and ignores `HTTP(S)_PROXY`; a deployment whose egress goes through a proxy, or that reads documents from an intranet host, turns the switch off, as the [network configuration](../configuration/config-technical/network-config.md) explains. Checking in the fetch helper rather than in input normalization is deliberate: a construct, a structured output or a function result can produce a URL as easily as an input can. The same helper reads the body as a stream under a byte cap, `[runtime.network] max_fetch_bytes` or a leaf's own limit when it is smaller, such as the conversion's `max_source_bytes`. It follows redirects by hand, closing each hop's response unread, refuses a body whose declared `Content-Length` passes its bound before reading it, the cap for an uncompressed body and the compressed bound for a compressed one, and decodes a `gzip` or `deflate` body itself in bounded steps, stopping once the decoded bytes pass the cap, or once the compressed bytes pass it by more than a fixed margin, with `RemoteFileTooLargeError` (`input.too_large`), whose `bound` says which of the two fired; any other content coding is refused unread, and a compressed body that is truncated or carries trailing data other than NUL padding after a `gzip` member is refused as undecodable. A URL serving more than the worker can hold, or a compression bomb, therefore fails its pipe rather than the worker.

### Prompts render in the leaf

Large texts take the same path as binary data in the other direction: a `Text`, `Markdown`, `Html` or `JSON` value may live in storage and travel as a reference, so a prompt that reads one can only be rendered where storage may be read, which is the leaf, never workflow code. The LLM entries of `ContentGeneratorProtocol` therefore take the prompt unrendered and return what they rendered beside what they generated, a change of plugin API 12 (`PLUGIN_API_VERSION` in `pipelex/plugins/contract.py`), so a content generator written against 11 is refused when its plugin is discovered. Plugin API 13 then made `make_llm_text` take the output's MIME type and return the generated text as a content the leaf may have stored (see [Large texts are stored where they are produced](#large-texts-are-stored-where-they-are-produced)), so one written against 12 is refused too:

| Entry | Takes | Returns |
|-------|-------|---------|
| `make_llm_text` | `unrendered_prompt: UnrenderedLLMPrompt`, `output_mime_type: str` | `LLMTextGeneration`: `text_content: TextContent`, `rendered_prompt: LLMPromptTrace` |
| `make_object` | `unrendered_prompt: UnrenderedLLMPrompt` | `LLMObjectGeneration`: `generated_object`, `rendered_prompt: LLMPromptTrace` |
| `make_object_list` | `unrendered_prompt: UnrenderedLLMPrompt` | `LLMObjectListGeneration`: `generated_objects`, `rendered_prompt: LLMPromptTrace` |
| `load_stored_texts` | `uri_references: list[UriReference]`, each a frozen model of `uri` and `position` | `list[str]`, the text behind each URL in order |

`UnrenderedLLMPrompt` (`pipelex/cogt/llm/unrendered_llm_prompt.py`) is what the operator prepares without IO: the system and user templates with their templating style, a working memory holding only the stuffs the templates and file references name, stored values still as references, the output structure prompt, the extra parameters, and the files the references named, registered and numbered, as a `PromptFileRegistrations` (`pipelex/cogt/templating/prompt_file_registrations.py`). It is a frozen model that serializes itself, so a host runtime passes it into the leaf like any other assignment, untouched. Its working memory crosses as a `TransportedMemory` (`pipelex/core/memory/memory_transport.py`): the memory as `WorkingMemory.dump_for_transport` writes it, and, when a stuff's concept is a bundle's or names no content class, the concepts and domains of the run's crate with none of its pipes and the whole crate's fingerprint. The leaf types it again through the memory transport the runtime hub serves (`get_memory_transport().unpacked(...)`, which `render_llm_prompt` calls): the operator's own memory when the leaf runs in the operator's process, and otherwise a memory hydrated from the transport form in the run's own library when this process holds it, in a library loaded from the concepts alone, with no library scope needed beforehand, which the process keeps by the concepts' fingerprint for the steps that follow (`pipelex/libraries/concepts_libraries.py`), or against the native concepts alone when the prompt reads only native stuffs. That library is current while the templates render. The interpreter installs that transport when it boots (`pipelex/runtime_bridge/primitives/memory_transport.py`); a kernel-only boot keeps the in-process one, which types only a memory packed in its own process. A stuff of a concept a bundle declares therefore renders on a worker that never loaded the method, as a pipe's output is typed again there. The prompt also carries the dotted paths through which its templates read (`read_paths`), which `parse_jinja2_read_paths` (`pipelex/tools/jinja2/jinja2_required_variables.py`) parses once per template source and category in a process and caches outside every model, so no pipe holds them. The leaf's first step is `render_llm_prompt` (`pipelex/kernel/llm_prompt_content.py`): it loads, under the run's read scope, the stored values the templates read, a value counting as read when its path equals a read path, is a prefix of one or is prefixed by one, compared segment by segment, so `{{ doc.a.b }}` loads `doc.a.b` and never reads a stored `doc.a.c` beside it; it then renders both templates against the registrations, and only then builds the assignment and calls the model. A template the sandbox refuses therefore raises in the leaf, and a host runtime's error converter must carry that error across intact. The prompt says where to locate such a refusal and whose fault it is: `system_template_field` and `user_template_field` name the pipe's fields the templates are written in, `system_prompt` and `prompt` for a `PipeLLM`, and `template_owner` says who wrote them. `PipeStructure`'s structuring prompt is Pipelex's own, written in no field of the pipe, so it names no field and is owned by Pipelex, and a refusal of it is `runtime.unexpected`, never blamed on the method. The rendered prompt comes back with the generation as an `LLMPromptTrace` (`pipelex/cogt/llm/llm_prompt_trace.py`), so the run's history records the prompt the model saw and a replay reads nothing from storage, without carrying through that history the stored texts the leaf loaded: each text up to `TRACED_PROMPT_TEXT_MAX_BYTES` (16 KiB of UTF-8) comes back whole, and a larger one as a `PromptTextPreview`, its start with the size in bytes and the SHA-256 of the whole, which the operator's execution data and the trace show as the preview followed by that size and digest. The model was sent the full prompt; only what comes back is cut. An object generation's object is an instance of the output's class, which the run's library built, so `LLMObjectGeneration` and `LLMObjectListGeneration` encode themselves as plain JSON data (`__json_encode__`, the hook kajson encodes through), each object by its fields' aliases, and decode on the far side, where the generation class is the bare one, with each object as a `GeneratedObjectData` that keeps its fields; the workflow side, which holds the output's class, validates it into that class with `revalidate_object_generation` or `revalidate_object_list_generation` (`pipelex/cogt/content_generation/object_revalidation.py`), with `dump_mode="json"`. `PipeStructure`'s structuring prompt takes the same path, with its source text as the one stuff in the memory, a native `Text` stuff whatever the source's concept.

`load_stored_texts` serves the readers that render in workflow code itself, a `PipeCondition` expression, a `PipeImgGen` prompt, a `PipeJudge`'s evidence and questions, a `PipeSearch` query and a `PipeCompose` template, each of which loads only the stored values its templates read before rendering: given each stored value's URL and the position that names it, it reads the text under the run's read scope, in every run mode, a dry run included, since a dry run routes on real values. The Office-to-PDF conversion of a prompt's documents stays a separate leaf, dispatched by the operator before the LLM leaf.

The in-process `ContentGenerator` renders with the storage provider it was built with. A host runtime's in-workflow generator dispatches the unrendered prompt to its LLM activity, which calls `render_llm_prompt` with the worker's storage provider, and implements `load_stored_texts` as an activity of its own. A template that cannot render as written fails in that activity as `Jinja2TemplateInvalidError`, and the host rebuilds it on the workflow side from the problem it carried across with `Jinja2TemplateInvalidError.from_problem(problem=...)`, which reads whose template it was from the problem's code and its fault from the `finding` parameter, so the operator answers it as it would in one process.

A structured generation never asks for a stored value's reference. The JSON schema an object assignment carries (`ObjectAssignment.object_class_schema`, `SearchObjectAssignment.output_class_schema`) and the one a provider shows the model are written under `generation_schema()` (`pipelex/core/stuffs/stored_value_content.py`), where a `Text`, `Markdown`, `Html` or `JSON` content, or a concept refining one, is its value alone, required, without `url`, `size`, `mime_type` and `preview`. So a model is asked for the text, never a URL, and a leaf rebuilding the class from the schema, which loses the rule that a content holds its value or a URL and never both, has no `url` for a dry run's mock to fill beside the value. The structured search runs its provider call under that scope on both arms, in `_run_structured_search` (`pipelex/cogt/content_generation/search_generate.py`), so an in-process search, which hands the provider the caller's own class, is asked for the value too. The output structure a `PipeLLM` object step or a `PipeStructure` step describes in its prompt (`derive_structure_prompt` in `pipelex/kernel/llm_ops.py`, printed by `StructurePrinter`) shows such a content the same way, its value's fields alone with the value required, so the prompt text never invites the model to write a `url` either. The class's own schema, which a pipe's input contract reads, keeps both forms.

---

## Kajson class resolution

Pipelex calls `kajson.loads()` with the per-call scoped class registry (see [Runtime Bridge & Transport](./runtime-bridge-and-transport.md#per-call-scoping)) and never with class source code. A class marker in a payload resolves, in order, against that explicit registry, then against `sys.modules`, then by importing the module path its `__module__` metadata names.

---

## File Reference

| Component | File |
|-----------|------|
| Assignment models (schema embedding) | `pipelex/cogt/content_generation/assignment_models.py` |
| Schema-to-model reconstruction | `pipelex/cogt/content_generation/schema_to_model_factory.py` |
| Content generator (type bridge) | `pipelex/cogt/content_generation/content_generator.py` |
| LLM generation functions | `pipelex/cogt/content_generation/llm_generate.py` |
| Unrendered prompt and its render | `pipelex/cogt/llm/unrendered_llm_prompt.py`, `pipelex/kernel/llm_prompt_content.py` |
| Generation results with the rendered prompt | `pipelex/cogt/llm/llm_generation.py` |
| Search generation functions | `pipelex/cogt/content_generation/search_generate.py` |
| Judgment generation function | `pipelex/cogt/content_generation/judgment_generate.py` |
| Generated content factory (storage) | `pipelex/cogt/content_generation/generated_content_factory.py` |
| Storing large texts, and reading them back | `pipelex/core/stuffs/stored_value_storer.py`, `pipelex/core/stuffs/stored_value_loader.py`, `pipelex/tools/uri/uri_text.py` |
| Kajson serialization | `kajson` (external PyPI package) |
| ImageContent model | `pipelex/core/stuffs/image_content.py` |
| PageContent model | `pipelex/core/stuffs/page_content.py` |

The host-runtime data converter and the `act_*` activities that carry these payloads are backend-specific and live in their plugin repos, not in open core.

---

## Next Steps

- [Runtime Bridge & Transport](./runtime-bridge-and-transport.md) — boundary DTOs, LibraryCrate propagation, deferred hydration, per-call scoping
- [Pipe Routing & Execution](./pipe-routing-and-execution.md) — how PipeJobs travel through the system
- [Architecture Overview](./architecture-overview.md) — the two-layer design and how components fit together
