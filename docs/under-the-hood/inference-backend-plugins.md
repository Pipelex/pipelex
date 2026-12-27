---
title: "Inference Backend Plugins"
description: "How Pipelex discovers inference backends through the plugin seam, the Inference SPI a backend plugin compiles against, and how to author one."
---

# Inference Backend Plugins

Every model call in Pipelex — an LLM completion, an image generation, a document extraction, a web search, a judgment, a transcription, a speech generation — is served by an **inference worker**. Which worker handles a given model is decided entirely by data: a model's `sdk` field selects a backend, and a **backend plugin** is what teaches Pipelex how to build the worker for that `sdk`.

Core names no backend by import or by string. The built-in drivers (OpenAI, Anthropic, Mistral, Bedrock, Google, FAL, HuggingFace, OpenRouter, Docling, …) are plugins too — they ride the exact same seam an out-of-tree plugin would. This page documents that seam, the **Inference SPI** a plugin compiles against, and how to write one.

---

## The seam in one view

```
boot (Pipelex.setup)
  └─ build_registrar(config, builtin_plugins=BUILTIN_PLUGINS, …)   # pure, import-light
       ├─ for each built-in plugin (both layers' halves, composed)
       └─ for each installed entry point in the requested groups
            #  "pipelex.plugins.kernel" alone on a kernel-only boot; both groups on a full one
            └─ plugin.register(registrar)        # side-effect-free
                 └─ registrar.add_inference_backend(family=…, sdk=…, make_worker=…)
  └─ InferenceBackendRegistry(registrar.inference_backends)   # stored on the hub

run time (e.g. LLMWorkerFactory.make_llm_worker)
  └─ model_handle = ModelHandle.make_for_inference_model(...)
  └─ make_worker = get_inference_backend_registry().lookup(family=LLM, sdk=model_handle.sdk, model=inference_model.name)
  └─ worker = make_worker(inference_model=…, backend=…, sdk_clients=…, reporting_delegate=…)
```

The worker factories (`LLMWorkerFactory`, `ImgGenWorkerFactory`, `ExtractWorkerFactory`, `SearchWorkerFactory`, `DocGenWorkerFactory`, `JudgmentWorkerFactory`) hold **no** `match` over SDK strings. They build a `ModelHandle`, resolve the `InferenceBackend` config, look up the backend's `make_worker` by `(family, sdk)`, and call it. A lookup miss raises a friendly `InferenceBackendNotFoundError` ("… Is its plugin installed and enabled?"), which reports `model.unavailable` with the model's handle, the family's model type (`InferenceFamily.model_type`, `text_extractor` for the extract family) and the reason `not_served`, since no backend serves the model.

---

## The contract: `PipelexPlugin`

A plugin is any object satisfying the `@runtime_checkable` `PipelexPlugin` protocol:

```python
class PipelexPlugin(Protocol):
    name: str  # unique, lowercase identifier (e.g. "openai")
    targets_api: int  # must equal PLUGIN_API_VERSION

    def register(self, registrar: PluginRegistrar) -> None: ...
```

`register` is the **only** method core calls, and it is **side-effect-free**: it may call the registrar's menu methods and nothing else — no hub access, no I/O, no client/SDK construction. This is what makes `build_registrar` safe to run more than once (it runs at boot, and again whenever the `pipelex plugins list` diagnostic command re-discovers plugins to print what each contributed).

`targets_api` is checked against `PLUGIN_API_VERSION`. A mismatch fails loud with `PluginApiVersionMismatchError` — a single coarse integer gate, not semver-range matching.

---

## Registering an inference backend

A backend plugin's `register` calls one menu method per `(family, sdk)` it serves:

```python
registrar.add_inference_backend(
    family=InferenceFamily.LLM,  # LLM | IMG_GEN | EXTRACT | SEARCH | DOC_GEN | JUDGMENT | TRANSCRIPTION | SPEECH_GEN
    sdk="acme",  # the model's `sdk` string
    make_worker=_make_acme_worker,  # a MakeWorkerFn (a plain callable)
    check_llm_request=_check_acme_request,  # optional, LLM family only: a CheckLLMRequestFn
    reasoning_levels=_ACME_REASONING_VOCABULARY,  # optional, LLM family only: a ReasoningLevelVocabulary
)
```

`check_llm_request` is how validation learns what the worker refuses. Every LLM worker runs a `check_request` classmethod before each provider call, which refuses, from the model's spec and the job params alone, a request it would refuse anyway: a reasoning setting the model's `thinking_mode` refuses, a reasoning budget where it takes only an effort, a thinking budget the call's `max_tokens` cannot hold, or a structured output it cannot generate. When a method loads, every `PipeLLM` and `PipeStructure` resolves its model setting to the model the deck serves and calls the check its backend registered, so such a step is refused as an `llm_setting_refused_by_model` item before a run spends anything. The item is shown to whoever wrote the setting, in the caller view too, so the refusal's text must name nothing your plugin keeps private: raise an `LLMSettingRefusedError(msg)` (`pipelex.cogt.exceptions`), worded for whoever wrote the setting, to have it shown as written, and any other refusal your check raises is named on the item by its code's sentence alone, its text riding only the operator's diagnostics. A built-in backend's refusal is shown with the model named by its deck handle. The registered check is import-light like `make_worker`, called with `inference_model`, `job_params` and `is_structured` as keyword arguments, and delegates to the worker class's own check, which builds no SDK client:

```python
def _check_acme_request(*, inference_model: InferenceModelSpec, job_params: LLMJobParams, is_structured: bool) -> None:
    from acme_pipelex.acme_worker import AcmeLLMWorker

    AcmeLLMWorker.check_request(inference_model=inference_model, job_params=job_params, is_structured=is_structured)
```

An LLM backend that registers no check is held to `LLMWorkerAbstract.check_request`, the rule every worker shares: a model whose spec declares `thinking_mode = "none"` takes no reasoning setting. A worker that refuses more overrides `check_request` from the same helpers its calls resolve the request with, so validation and the call never disagree. A check raising `MissingDependencyError`, because the backend's SDK is not installed, leaves the step to the run. A plugin that builds one of the built-in workers for its own `sdk` registers a check calling that worker's `check_request`, as the built-in plugins do.

`reasoning_levels` is for a worker that holds a request to the levels a model declares as its `reasoning_levels` valued constraint, as the built-in OpenAI, Google and Mistral workers do. A `ReasoningLevelVocabulary` (`pipelex.plugins.inference_backend_registry`) gives the words of the reasoning scale the worker sends and the thinking mode it sends them in, since a worker reads the levels in one mode only:

```python
_ACME_REASONING_VOCABULARY = ReasoningLevelVocabulary(levels=frozenset({"low", "medium", "high"}), thinking_mode=ThinkingMode.ADAPTIVE)
```

Both `check_llm_request` and `reasoning_levels` are for the LLM family only, and a backend of another family passing either is refused with `InferenceBackendRegistrationError`. The boot, and `pipelex doctor`, read every model the deck serves and refuse one whose `reasoning_levels` would be ignored or could not be sent: a declaration on a model whose backend registered no vocabulary, one on a model in another thinking mode, and one naming a level the worker has no word for. The refusal is the inference backend library's, naming the model, its backend and its `sdk`. A plugin that builds one of the built-in workers for its own `sdk` registers the vocabulary that worker sends, as the built-in plugins do for every `sdk` they serve with it.

A registry key is `(family, sdk)`. The same `sdk` string may appear in two families (e.g. `google` serves both `LLM` and `IMG_GEN`); they are distinct keys. A duplicate `(family, sdk)` fails loud with `DuplicateInferenceBackendError` naming **both** contributing plugins.

One plugin may register across several families from a single `register` — `openai` and `google` serve `LLM` + `IMG_GEN`, `mistral` serves `LLM` + `EXTRACT`, `linkup` serves `EXTRACT` + `SEARCH`, and `typesafe` serves `JUDGMENT` alone. This is the cross-family-vendor coordination point: one plugin, many backends. No built-in plugin serves `TRANSCRIPTION` or `SPEECH_GEN`: a plugin brings them, the hosted plane's gateway client among them, and declares its models with `add_internal_model` or in a backend file of its own. `DOC_GEN` is the family of the document engines a `PipeDocGen` step prints with, local libraries rather than inference, which the built-in `reportlab` plugin and the Pipelex document generation plugin serve (see [Document Engine Plugins](document-engine-plugins.md)).

A plugin whose backend runs without an external service, such as a document engine, may also declare the models it serves rather than leave them to a backend file. `add_internal_model(name=…, spec=…)` declares a model in the `internal` backend, the spec being the table a backend file would hold for it, and `add_doc_gen_default(doc_gen_format=…, source=…, model=…)` declares the model deck's default engine for a document format and source. Both are stored at registration and merged by the model manager at boot, and [Document Engine Plugins](document-engine-plugins.md#registering-an-engine) gives their rules.

---

## `MakeWorkerFn` — the locked call shape

A backend is a typed **callable**, not a one-method object. Its signature is the contract:

```python
def _make_acme_worker(
    *,
    inference_model: InferenceModelSpec,
    backend: InferenceBackend,
    sdk_clients: SdkClientRegistry,
    reporting_delegate: ReportingProtocol | None,
) -> InferenceWorkerAbstract: ...
```

The factory always passes all four keyword arguments. A stateless backend simply ignores the ones it doesn't need (`# noqa: ARG001` on the unused parameter — see the built-in `pypdfium2` and `azure_rest` plugins).

Two invariants shape what goes *inside* the closure:

- **Import-light.** The plugin module must import no backend SDK at module load. Do the SDK import **inside** the closure (`# noqa: PLC0415`), so merely discovering the plugin never pulls a heavy/optional dependency. Booting Pipelex with the built-ins registered imports none of `anthropic`, `mistralai`, `google.genai`, `boto3`, `fal_client`, `huggingface_hub`, `docling`, `linkup`, `typesafe_sdk`, … — enforced by a subprocess import-blocker guard.
- **Fail at use, not at boot.** Guard an optional dependency with `require_sdk(...)` *inside* the closure. A missing extra then raises `MissingDependencyError` (naming the package and the `pipelex[<extra>]` install hint) only when the backend is actually used. `require_sdk` checks that the package is importable, not its version, and an extra's versions bind only the install that names the extra. A built-in backend whose worker needs the versions its extra declares uses `require_extra(extra=..., msg=...)` instead, as the Mistral one does: it reads them from pipelex's own metadata and refuses a package that is absent or at another version.

Client memoization goes through `sdk_clients.get_or_create(handle=…, build=lambda: …)` — the registry caches one SDK client per `ModelHandle`, so repeated worker construction reuses the connection.

---

## Listing models — an optional capability

Alongside its worker factory, a backend plugin **may** register a model lister — the callable behind `pipelex show models <backend>`. It is optional: a backend that cannot enumerate its models simply never calls `add_model_lister`, and the listing command reports that SDK as unsupported-for-listing. The contract grows by one *optional* method, so progressive disclosure is preserved.

```python
registrar.add_model_lister(sdk="acme", lister=_list_acme_models)
```

A `ListModelsFn` mirrors `MakeWorkerFn` — import-light to reference, lazy inside. It is always `async` (the listing loop awaits it) and is keyed by `sdk` alone (listing is per-SDK, not per-`(family, sdk)`):

```python
async def _list_acme_models(
    *,
    sdk: str,
    backend_name: str,
    backend: InferenceBackend,
    flat: bool,
    any_listed: bool,
) -> None:
    from my_pkg.acme_list import list_acme_models  # noqa: PLC0415

    await list_acme_models(sdk=sdk, backend_name=backend_name, backend=backend, flat=flat, any_listed=any_listed)
```

The same import-light / fail-at-use rules apply: a missing optional extra must raise `MissingDependencyError` only when the backend is actually listed — use the `require_sdk(...)` helper, or an equivalent `find_spec` guard inside the function the lister delegates to (most built-in listers do the latter, reusing the guard already in their `list_*_models` functions). If a registered lister's client variant cannot enumerate models at runtime (e.g. a Bedrock-backed Anthropic client), raise `ModelListingUnsupportedError(sdk=…)`: the loop treats that as the same soft "unsupported for listing" outcome as a missing lister — never a hard failure. A duplicate `sdk` lister fails loud with `DuplicateModelListerError` naming both plugins.

---

## Authoring a backend plugin (minimal example)

[Writing an Inference Plugin](writing-an-inference-plugin.md) walks through a complete plugin you can install and run with no API key, from its entry point to a method served by its model. The example below shows what a plugin wrapping a real SDK adds to that.

A complete LLM backend plugin for a hypothetical `acme` SDK:

```python
# acme_plugin.py
from pipelex.cogt.inference.inference_worker_abstract import InferenceWorkerAbstract
from pipelex.cogt.model_backends.backend import InferenceBackend
from pipelex.cogt.model_backends.model_spec import InferenceModelSpec
from pipelex.plugins.contract import PLUGIN_API_VERSION
from pipelex.plugins.inference_backend_registry import InferenceFamily, require_sdk
from pipelex.plugins.model_handle import ModelHandle
from pipelex.plugins.registrar import PluginRegistrar
from pipelex.plugins.sdk_client_registry import SdkClientRegistry
from pipelex.reporting.reporting_protocol import ReportingProtocol

_ACME_MISSING_MSG = "The acme SDK is required in order to use Acme models."


def _make_acme_worker(
    *,
    inference_model: InferenceModelSpec,
    backend: InferenceBackend,
    sdk_clients: SdkClientRegistry,
    reporting_delegate: ReportingProtocol | None,
) -> InferenceWorkerAbstract:
    require_sdk(spec="acme", extra="acme", msg=_ACME_MISSING_MSG)

    from acme import AcmeClient  # noqa: PLC0415

    from my_pkg.acme_llm_worker import AcmeLLMWorker  # noqa: PLC0415

    model_handle = ModelHandle.make_for_inference_model(inference_model=inference_model)
    sdk_instance = sdk_clients.get_or_create(
        handle=model_handle,
        build=lambda: AcmeClient(api_key=backend.api_key),
    )
    return AcmeLLMWorker(
        sdk_instance=sdk_instance,
        inference_model=inference_model,
        reporting_delegate=reporting_delegate,
    )


class AcmePlugin:
    name = "acme"
    targets_api = PLUGIN_API_VERSION

    def register(self, registrar: PluginRegistrar) -> None:
        registrar.add_inference_backend(family=InferenceFamily.LLM, sdk="acme", make_worker=_make_acme_worker)
```

### Shipping it as an out-of-tree plugin

Declare an entry point in the `pipelex.plugins.kernel` group; discovery finds it automatically once the distribution is installed (no central enable-list — *presence* is the source of truth):

```toml
# pyproject.toml of your plugin package
[project.entry-points."pipelex.plugins.kernel"]
acme = "my_pkg.acme_plugin:AcmePlugin"
```

**The group declares your layer, and the choice is not cosmetic.** An inference backend is kernel-layer — it constructs a worker, never a `Pipe` — so it belongs in `pipelex.plugins.kernel`, and a kernel-only boot reads that group and finds it. Publish the same plugin under `pipelex.plugins.interpreter` and a kernel-only boot never even *imports* your module, so your backend is simply absent. The reverse mistake fails loudly instead: a `pipelex.plugins.kernel` plugin whose `register` reaches an interpreter-layer capability — `add_orchestrator`, `add_bundle_validator`, `add_pipe_func_executor`, `add_pipe_func_package_offer`, or the three hub slots that hand back a `Pipe`-aware object (`claim_pipe_router`, `claim_pipe_run`, `claim_pipe_func_executor`) — raises `PluginLayerViolationError` naming the capability and the group to move to. The other slots are kernel-tier and a kernel-group plugin may claim them freely: `claim_content_generator`, `claim_task_manager`, `claim_isolated_execution_probe`, `claim_method_file_store`. The restriction is one-directional — an interpreter-group plugin may contribute kernel-tier capabilities too.

The single pre-split `pipelex.plugins` group is retired. It is not ignored: a plugin still published there fails startup with `RetiredPluginEntryPointGroupError`, because the alternative — being silently undiscovered — is the expensive failure to diagnose.

The entry point may resolve to a plugin instance or a zero-argument factory. A broken entry point is isolated and reported as `BrokenPluginError`, never a silent skip.

### Disabling a discovered plugin

`build_registrar` skips (and logs) any plugin whose `name` appears in the core-owned `runtime.plugins.disabled` denylist:

```toml
# .pipelex/pipelex.toml
[runtime.plugins]
disabled = ["acme"]
```

For external entry points the denylist is matched against the **entry-point name** *before* the plugin is loaded, so a broken or dependency-missing installed plugin can still be disabled to recover startup (it would otherwise raise `BrokenPluginError` at load). A working external plugin that sets a `name` different from its entry-point name is denylistable by **either** name.

Disabling a core-unconditional plugin (`openai`) is a configuration error, not a no-op — it raises `CoreUnconditionalPluginDisabledError`. There is intentionally **no** allowlist: a plugin's presence (built-in or installed entry point) is what enables it.

Use `pipelex plugins list` to see every discovered plugin, the entry-point group it was found under, what each contributed, and its denylist state. The **Group** column is the first thing to read when a plugin is missing: a built-in shows `—`, and an external plugin that resolved to the wrong layer shows it there.

---

## Declaring the error codes a plugin raises

Every error a plugin raises reports a public registry code, a closed plugin's included: a caller reads the code, its page and its next step whatever plugin raised it. A plugin's error class declares its code as its `error_code`, one code, an `ErrorCodeSet` whose raise sites choose one with `.with_error_code(...)`, or an `InheritsCause` that takes its cause's code, and every code comes from the MTHDS core (`CoreCode`) or from Pipelex's registry (`PipelexErrorCode`). A plugin defines no code of its own. A failure a worker builds by hand with an `InferenceErrorCategory` and no code reports the category's own code (`InferenceErrorCategory.default_error_code`) when no cause carries one, so that a transient failure, which the run repeats, never reports a failure no retry clears.

The plugin also declares, in its `register`, every code its errors can carry:

```python
from mthds.protocol.problem.registry import CoreCode

from pipelex.errors.registry.pipelex_codes import PipelexErrorCode


def register(self, registrar: PluginRegistrar) -> None:
    registrar.declare_error_codes(codes=(CoreCode.PROVIDER_FAILED, PipelexErrorCode.DOCGEN_PRINT_TIMEOUT, "pipelex.docgen.template_invalid"))
    # ...and the plugin's backends
```

A code is given as its constant or as its string. Each one is parsed at boot, and a code neither registry defines refuses the boot with `PluginErrorCodeNotRegisteredError` (`pipelex.plugin.broken`), naming the plugin and the code, before any of the plugin's codes is bound. A release of the plugin built against codes this Pipelex does not define therefore fails where its operator sees it, never on a caller's run. Several plugins may declare the same code, since a public code means one thing whoever raises it. The registrar keeps the bound codes per plugin in `declared_error_codes`, and the seam belongs to no layer, so a `pipelex.plugins.kernel` plugin declares its codes as an interpreter plugin does.

## The Inference SPI

What an out-of-tree backend plugin imports *is* the contract. The published surface is listed below, one module per row, grouped by what a plugin does with it. The plugin contract and the worker contracts are what every backend plugin needs; the rest is what a plugin reaching an OpenAI-, Anthropic- or Mistral-compatible service, or a gateway with error codes of its own, builds on.

**The plugin contract**

| Symbol | Module | Role |
|--------|--------|------|
| `PipelexPlugin`, `PLUGIN_API_VERSION` | `pipelex.plugins.contract` | the plugin protocol + version gate |
| `PluginRegistrar` | `pipelex.plugins.registrar` | the accumulator `register` writes into |
| `InferenceFamily`, `MakeWorkerFn`, `CheckLLMRequestFn`, `require_sdk`, `require_extra` | `pipelex.plugins.inference_backend_registry` | family enum, the worker factory and LLM request check callable types, dependency guards (`require_extra` reads pipelex's own extras, so it is for the built-in backends) |
| `ReasoningLevelVocabulary` | `pipelex.plugins.inference_backend_registry` | the reasoning levels an LLM worker sends and the thinking mode it sends them in, passed as `reasoning_levels` to `add_inference_backend` |
| `ThinkingMode` | `pipelex.cogt.llm.thinking_mode` | the thinking mode a model declares and a reasoning-level vocabulary names: `none`, `manual` or `adaptive` |
| `ListModelsFn` | `pipelex.plugins.model_lister_registry` | the optional model-listing callable type |
| `ModelListingUnsupportedError` | `pipelex.cogt.exceptions` | soft signal a lister raises when its client variant cannot list |
| `ModelHandle` | `pipelex.plugins.model_handle` | the backend selector derived from a model spec |
| `SdkClientRegistry` | `pipelex.plugins.sdk_client_registry` | per-handle client memoization |
| `InferenceModelSpec` | `pipelex.cogt.model_backends.model_spec` | the resolved model record |
| `InferenceBackend` | `pipelex.cogt.model_backends.backend` | the backend config record (api key, extras) |
| `MissingDependencyError` | `pipelex.exceptions` | raised by `require_sdk` and `require_extra` |

**The worker contracts, their jobs and their outputs**

| Symbol | Module | Role |
|--------|--------|------|
| `InferenceWorkerAbstract` | `pipelex.cogt.inference.inference_worker_abstract` | the base of every worker a plugin returns |
| `InferenceJobAbstract` | `pipelex.cogt.inference.inference_job_abstract` | the base of every job a worker serves |
| `LLMWorkerAbstract` | `pipelex.cogt.llm.llm_worker_abstract` | the LLM worker contract |
| `LLMJob` | `pipelex.cogt.llm.llm_job` | the LLM job |
| `LLMJobParams` | `pipelex.cogt.llm.llm_job_components` | the LLM job's parameters, which an LLM request check reads |
| `ImgGenWorkerAbstract` | `pipelex.cogt.img_gen.img_gen_worker_abstract` | the image-generation worker contract |
| `ImgGenJob` | `pipelex.cogt.img_gen.img_gen_job` | the image-generation job |
| `ImgGenJobParams` | `pipelex.cogt.img_gen.img_gen_job_components` | the image-generation job's parameters |
| `GeneratedImageRawDetails` | `pipelex.cogt.image.generated_image` | what an image worker returns per image |
| `ImageSize` | `pipelex.cogt.image.image_size` | an image's pixel size |
| `ImageFormat` | `pipelex.tools.misc.image_utils` | an image's file format |
| `ExtractWorkerAbstract` | `pipelex.cogt.extract.extract_worker_abstract` | the extraction worker contract |
| `ExtractJob` | `pipelex.cogt.extract.extract_job` | the extraction job |
| `ExtractOutput` | `pipelex.cogt.extract.extract_output` | what an extraction worker returns |
| `ExtractInputError` | `pipelex.cogt.extract.exceptions` | an extraction input the worker cannot take |
| `SearchWorkerAbstract` | `pipelex.cogt.search.search_worker_abstract` | the search worker contract |
| `SearchJob` | `pipelex.cogt.search.search_job` | the search job |
| `extract_structured_search_payload` | `pipelex.cogt.search.structured_search_payload` | turns a sourced answer into the structured output a search pipe asks for |
| `SearchResultContent` | `pipelex.core.stuffs.search_result_content` | a search result |
| `DocumentContent` | `pipelex.core.stuffs.document_content` | a source document a search result cites |
| `JudgmentWorkerAbstract` | `pipelex.cogt.judgment.judgment_worker_abstract` | the judgment worker contract |
| `JudgmentJob` | `pipelex.cogt.judgment.judgment_job` | the judgment job: one prompt, and the questions asked about it by key |
| `JudgmentPrompt` | `pipelex.cogt.judgment.judgment_models` | the evidence a judgment presents: the rendered prompt text, with the images and documents it numbers |
| `JudgmentKind`, `JudgmentQuestion`, `YesNoQuestion`, `YesNoCriteria`, `ChoiceQuestion`, `RatingQuestion`, `RatingLevel` | `pipelex.cogt.judgment.judgment_models` | the closed questions a judgment asks: yes/no with optional criteria for both sides, a choice among described options, a rating on a scale of levels each with a label, a description or both |
| `JudgmentAnswer`, `YesNoAnswer`, `ChoiceAnswer`, `RatingAnswer`, `JudgmentRefusal`, `JudgmentOutcome` | `pipelex.cogt.judgment.judgment_models` | what a judgment worker returns per question: an answer of the question's kind, or a refusal when the model declines it |
| `TranscriptionWorkerAbstract` | `pipelex.cogt.transcription.transcription_worker_abstract` | the transcription worker contract: a worker implements `_transcribe` and returns a `TranscriptionResult`; the base records the billed seconds, rounded up, as the call's usage, fills the transcript's `language` and `duration_seconds` from the step and the recording when the model gives neither, fails the call with `TranscriptionSpeakerMissingError` on a segment without a speaker, or with a blank one, when the step asks for speakers, and fails it as `provider.response_invalid` when the hook cannot build a valid transcript from the answer; a hook that refuses a billed answer records the billed seconds first with `record_unit_priced_usage` |
| `TranscriptionJob`, `TranscriptionJobParams` | `pipelex.cogt.transcription.transcription_job` | the transcription job: one recording, an `AudioContent` read by its URL, which the job carries without the `public_url` a caller may have chosen, and what the step asks of its transcript, a BCP 47 `language`, a `vocabulary` to expect and whether every segment names its `speakers` |
| `TranscriptionResult` | `pipelex.cogt.transcription.transcription_models` | what a transcription worker returns: the transcript and the seconds the provider billed |
| `TranscriptContent`, `TranscriptSegmentContent` | `pipelex.core.stuffs.transcript_content` | the MTHDS `Transcript` and its segments, which the content class holds to the standard's invariants |
| `AudioContent` | `pipelex.core.stuffs.audio_content` | the MTHDS `Audio`: a recording to transcribe, or the speech a speech worker wrote once stored |
| `SpeechGenWorkerAbstract` | `pipelex.cogt.speech_gen.speech_gen_worker_abstract` | the speech generation worker contract: a worker implements `_gen_speech` and returns a `SpeechGenResult`; the base records the billed characters as the call's usage, and fails the call as `provider.response_invalid` when the hook cannot build valid audio from the answer; a hook that refuses a billed answer records the billed characters first with `record_unit_priced_usage` |
| `SpeechGenJob`, `SpeechGenJobParams` | `pipelex.cogt.speech_gen.speech_gen_job` | the speech generation job: the text exactly as the model is given it, and the `voice`, `speed` and `output_format` the step asks for, each absent for the model's own |
| `SpeechGenResult`, `GeneratedSpeech`, `SpeechOutputFormat` | `pipelex.cogt.speech_gen.speech_gen_models` | what a speech worker returns: the audio's bytes and media type, its length when known, and the characters the provider billed; the formats a step may ask for, `mp3`, `wav` and `ogg_opus`, with their media types |
| `PromptImage` | `pipelex.cogt.image.prompt_image` | an image a prompt presents, by URI, inline or as bytes |
| `PromptDocument` | `pipelex.cogt.document.prompt_document` | a document a prompt presents, by URI, inline or as bytes |
| `DocGenWorkerAbstract` | `pipelex.cogt.doc_gen.doc_gen_worker_abstract` | the document-generation worker contract |
| `RenderJob`, `RenderedDocument`, `RenderResources`, `LoadedResource` | `pipelex.cogt.doc_gen.render_job` | the job a document engine prints, the file it returns, and how it reads a file the document names, with that file's media type |
| `NbTokensByCategoryDict`, `TokenCategory` | `pipelex.cogt.usage.token_category` | the token usage a worker reports |
| `PricingUnit` | `pipelex.cogt.usage.pricing_unit` | what a usage counts: tokens, or requests, pages, seconds of audio or characters spoken, priced as tokens |
| `record_unit_priced_usage` | `pipelex.cogt.usage.usage_cost` | records a call billed by the request, the page, the second or the character on its usage |
| `BaseModelTypeVar` | `pipelex.tools.typing.pydantic_utils` | the schema type variable of a structured-output signature |
| `CogtError`, `SdkTypeError`, `ImgGenGenerationError`, `ImgGenParameterError`, `InferenceErrorCategory` | `pipelex.cogt.exceptions` | the inference error bases and categories a worker raises with |
| `LLMCapabilityError` | `pipelex.cogt.exceptions` | a request the model refuses, raised by an LLM request check |
| `JudgmentJobFailureError`, `JudgmentModelNotFoundError`, `JudgmentCapabilityError`, `JudgmentAnswerMismatchError` | `pipelex.cogt.exceptions` | the judgment family's errors a worker raises: a failed call, a model the service does not serve, a file the model cannot read, answers that do not match the questions |
| `TranscriptionJobFailureError`, `TranscriptionModelNotFoundError`, `TranscriptionSpeakerMissingError` | `pipelex.cogt.exceptions` | the transcription family's errors: a failed call, a model the service does not serve, and a segment without a speaker when the step asks for speakers, which the base raises itself |
| `SpeechGenJobFailureError`, `SpeechGenModelNotFoundError` | `pipelex.cogt.exceptions` | the speech generation family's errors: a failed call, reported as `provider.outcome_unknown` once the request was sent since a speech generation is not repeated, and a model the service does not serve |

A worker implements the provider half of a call, `_gen_text` or `_extract_pages` for instance, and records the usage the provider answered with on its job's report. The base around it logs the event every call ends with, `Inference call ends`, with that usage, its cost, its duration and its outcome, so a worker logs nothing for the call itself (see [Summary events](../tools/logging.md#summary-events)). A provider that bills by the request or by the page rather than by the token is recorded with `record_unit_priced_usage(tokens_usage=…, pricing_unit=PricingUnit.REQUEST, nb_units=1)`; the transcription and speech generation bases record their own usage this way, by the second and by the character, from the count their worker returns, which writes each unit as a million tokens in and out so the per-million rates price one unit, and marks the usage so the event keeps the call's cost and writes no token counts; a worker never writes those counts itself.

**Building on an OpenAI-, Anthropic- or Mistral-compatible service**

| Symbol | Module | Role |
|--------|--------|------|
| `BackendExtrasFactory` | `pipelex.plugins.backend_extras_factory` | the per-request headers and body additions a worker asks its factory for, and its `is_storage_uri_enabled` flag, which keeps stored prompt files as references for a backend that reads Pipelex storage itself ([Storage Provider Plugins](storage-provider-plugins.md#a-backend-that-reads-the-storage-itself)) |
| `OpenAICompletionsFactory` | `pipelex.providers.openai.openai_completions_factory` | extension base for a Chat Completions service: messages, client, extras |
| `OpenAIResponsesFactory` | `pipelex.providers.openai.openai_responses_factory` | extension base for a Responses service |
| `OpenAICompletionsLLMWorker` | `pipelex.providers.openai.openai_completions_llm_worker` | the Chat Completions LLM worker, built with a factory |
| `OpenAIResponsesLLMWorker` | `pipelex.providers.openai.openai_responses_llm_worker` | the Responses LLM worker, built with a factory |
| `OPENAI_REASONING_LEVELS` | `pipelex.providers.openai.openai_config` | the reasoning efforts the OpenAI LLM workers send, the levels of the vocabulary a backend built on them registers with `thinking_mode=ThinkingMode.MANUAL`, the only mode those workers send an effort in |
| `OpenAICompletionsImgGenWorker` | `pipelex.providers.openai.openai_completions_img_gen_worker` | the image worker over Chat Completions, built with a factory and, for a service with one, its fixed output format |
| `AnthropicLLMWorker` | `pipelex.providers.anthropic.anthropic_llm_worker` | the Anthropic-protocol LLM worker, built with an optional extras factory |
| `AnthropicFactory`, `AnthropicSdkVariant` | `pipelex.providers.anthropic.anthropic_factory` | the Anthropic-protocol client, for a variant named apart from the sdk token |
| `MistralLLMWorker` | `pipelex.providers.mistral.mistral_llm_worker` | the Mistral-protocol LLM worker, built with an optional extras factory whose headers ride on each call; the Mistral SDK takes no body additions, so a factory asking for some is refused |
| `MISTRAL_REASONING_LEVELS` | `pipelex.providers.mistral.mistral_config` | the reasoning efforts the Mistral LLM worker sends, the levels of the vocabulary a backend built on it registers with `thinking_mode=ThinkingMode.MANUAL`, the only mode that worker sends an effort in |
| `MistralExtractWorker` | `pipelex.providers.mistral.mistral_extract_worker` | the Mistral OCR worker, built with an optional extras factory whose headers ride on the OCR call and on the upload and signed URL of a local document |
| `MistralFactory` | `pipelex.providers.mistral.mistral_factory` | the Mistral client, built against the backend's `endpoint` when it declares one, with the key in the header the backend's `auth_header` extra names, rather than as a Bearer token, when it names one, and the messages the LLM worker sends |
| `request_with_transport_retry` | `pipelex.cogt.inference.transport_retry` | the transport retry a plain-HTTP client wraps its calls in |
| `ImgGenArgsFactory`, `ImageFileTuple` | `pipelex.cogt.img_gen.img_gen_args_factory` | the portable image-generation arguments, mapped to an Images API |
| `ImgGenGeminiMapping` | `pipelex.cogt.img_gen.img_gen_gemini_mapping` | the portable aspect ratio and size, mapped to Gemini's image config |
| `AspectRatioTaxonomy` | `pipelex.cogt.img_gen.img_gen_model_rules` | the aspect-ratio vocabulary a model's rules name |
| `prep_prompt_images` | `pipelex.cogt.image.prompt_image_utils` | prompt images, prepared for a request |
| `PromptImageDetail` | `pipelex.cogt.image.prompt_image` | the detail level a prompt image asks for |
| `prep_prompt_documents` | `pipelex.cogt.document.prompt_document_utils` | prompt documents, prepared for a request |
| `PreparedFileBase64`, `PreparedFileHttpUrl`, `PreparedFileStorageUri`, `PreparedFileLocalPath` | `pipelex.tools.uri.prepared_file` | the forms a prepared file takes |
| `make_base64_url_from_any_uri` | `pipelex.tools.uri.uri_base64` | a file reference, inlined as a data URL |
| `load_bytes_from_any_uri` | `pipelex.tools.uri.uri_bytes` | a file reference, read into its bytes whatever its format, and under `max_bytes` when a plugin gives one |
| `parse_data_url` | `pipelex.tools.uri.data_url` | a data URL, read into its media type, whether it is base64, and its payload |

**Errors: distilling, classifying and rendering a failure**

| Symbol | Module | Role |
|--------|--------|------|
| `ProviderErrorMetadata`, `UserAction`, `UserActionKind` | `pipelex.cogt.inference.error_classification` | the structured failure a worker distils, and the advice it carries |
| `retry_after_seconds_from_headers`, `parse_retry_after_seconds`, `error_code_from_body_code_first` | `pipelex.cogt.inference.error_classification` | the parsers a distiller of a plain-HTTP failure shares: the delay from a response's headers (`retry-after-ms` first when it is above zero, then `Retry-After`), the delay from a lone `Retry-After` value, and the error code of an OpenAI-shaped body, read `code` first |
| `ProviderName` | `pipelex.cogt.inference.provider_name` | which provider a distilled failure reports |
| `classify_inference_error`, `InferenceErrorFamily`, `ClassificationResult` | `pipelex.cogt.inference.error_classify` | the shared Classify step, called with the family of the failed call (`classify_inference_error(metadata, family=InferenceErrorFamily.LLM)`), which picks the category and the registry code together |
| `render_inference_error` | `pipelex.cogt.inference.error_render` | the shared Render step, which constructs the family's error with the code the Classify step picked |
| `ServiceErrorCode` | `pipelex.cogt.inference.service_error_vocabulary` | one error code a plugin's service emits, with the registry code it reports, contributed through `PluginRegistrar.add_service_error_codes` ([Service Error Codes](service-error-codes.md)) |
| `INFERENCE_FAILURE_CODES` | `pipelex.cogt.exceptions` | the registry codes every family's failure class declares, which a classification and a service error code pick from |
| `CoreCode` | `mthds.protocol.problem.registry` | the MTHDS core's public error codes |
| `PipelexErrorCode` | `pipelex.errors.registry.pipelex_codes` | Pipelex's own public error codes |
| `ErrorCodeSet`, `InheritsCause`, `ABSTRACT_ERROR` | `pipelex.errors.error_code_declaration` | how a plugin's error class declares its code: a set its raise sites choose from, its cause's code, or none for a base never raised |

**The runtime a worker runs in**

| Symbol | Module | Role |
|--------|--------|------|
| `get_config` | `pipelex.config` | the runtime configuration |
| `get_storage_provider` | `pipelex.runtime_hub` | the storage a worker reads a stored input from |
| `JobMetadata` | `pipelex.system.job_metadata` | the run and the step a job belongs to |
| `ReportingProtocol` | `pipelex.reporting.reporting_protocol` | where a worker reports its usage |

The SPI is a documented, versioned **module/symbol list** gated by `PLUGIN_API_VERSION` — not an `__init__.py` re-export shim (the repo bans re-exports; import by full path). Anything a plugin needs to import outside this surface is a design gap to resolve, not an accident to live with: either the symbol is published here, or the plugin keeps its own copy of it. Pipelex's own out-of-tree inference plugin is held to it by a test, in that plugin's repository, that scans its imports against this table.

---

## Fail-loud guarantees

| Condition | Error |
|-----------|-------|
| `targets_api` ≠ `PLUGIN_API_VERSION` | `PluginApiVersionMismatchError` |
| published under the retired `pipelex.plugins` group | `RetiredPluginEntryPointGroupError` (names the plugins and the group each should move to) |
| a `pipelex.plugins.kernel` plugin registers an interpreter-layer capability | `PluginLayerViolationError` (names the capability and the group to move to) |
| duplicate `(family, sdk)` | `DuplicateInferenceBackendError` (names both plugins) |
| duplicate `sdk` model lister | `DuplicateModelListerError` (names both plugins) |
| a service error code two plugins contribute | `DuplicateServiceErrorCodeError` (names both plugins) |
| a service error code the runtime classifies itself | `ReservedServiceErrorCodeError` |
| a declared error code neither the MTHDS core nor Pipelex's registry defines | `PluginErrorCodeNotRegisteredError` (names the plugin and the code) |
| `name` in `runtime.plugins.disabled` but core-unconditional | `CoreUnconditionalPluginDisabledError` |
| entry point raises while loading/registering | `BrokenPluginError` |
| lookup for an unregistered `(family, sdk)` | `InferenceBackendNotFoundError` ("… Is its plugin installed and enabled?") |
| optional SDK missing at use | `MissingDependencyError` (package + `pipelex[<extra>]` hint) |

---

## Related

- [Writing an Inference Plugin](writing-an-inference-plugin.md) — a complete plugin, installed and run end to end with no API key
- [Orchestrator Plugins](orchestrator-plugins.md) — the other per-call seam, riding the same discovery/denylist machinery
- [Storage Provider Plugins](storage-provider-plugins.md) — the config-selected-singleton seam (storage backend by `runtime.storage.method`)
- [Secrets Provider Plugins](secrets-provider-plugins.md) — the config-selected-singleton seam (secrets backend by `runtime.secrets.method`)
- [Pipe Routing & Execution](pipe-routing-and-execution.md) — where worker construction sits in the run path
- [Error Model](error-model.md) — how these errors render and dereference
- [Architecture Overview](architecture-overview.md)
