import importlib.metadata
import importlib.util
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol, TypeAlias

from packaging.requirements import Requirement

from pipelex.cogt.exceptions import InferenceBackendLibraryError
from pipelex.cogt.inference.inference_worker_abstract import InferenceWorkerAbstract
from pipelex.cogt.llm.reasoning_config_base import REASONING_LEVEL_SCALE
from pipelex.cogt.llm.thinking_mode import ThinkingMode
from pipelex.cogt.model_backends.model_type import ModelType
from pipelex.plugins.exceptions import InferenceBackendNotFoundError
from pipelex.system.exceptions import MissingDependencyError
from pipelex.tools.misc.package_utils import get_package_name

if TYPE_CHECKING:
    from pipelex.cogt.llm.llm_job_components import LLMJobParams
    from pipelex.cogt.model_backends.model_spec import InferenceModelSpec


class InferenceFamily(StrEnum):
    LLM = "llm"
    IMG_GEN = "img_gen"
    EXTRACT = "extract"
    SEARCH = "search"
    DOC_GEN = "doc_gen"
    JUDGMENT = "judgment"
    TRANSCRIPTION = "transcription"
    SPEECH_GEN = "speech_gen"

    @property
    def model_type(self) -> ModelType:
        """The kind of model this family's worker calls, which a model the family cannot serve is named as."""
        match self:
            case InferenceFamily.LLM:
                return ModelType.LLM
            case InferenceFamily.IMG_GEN:
                return ModelType.IMG_GEN
            case InferenceFamily.EXTRACT:
                return ModelType.TEXT_EXTRACTOR
            case InferenceFamily.SEARCH:
                return ModelType.SEARCH
            case InferenceFamily.DOC_GEN:
                return ModelType.DOC_GEN
            case InferenceFamily.JUDGMENT:
                return ModelType.JUDGMENT
            case InferenceFamily.TRANSCRIPTION:
                return ModelType.TRANSCRIPTION
            case InferenceFamily.SPEECH_GEN:
                return ModelType.SPEECH_GEN


# The uniform inference-backend factory. A backend plugin registers one of these
# per (family, sdk) it serves. It is import-light to *reference* (a plain
# callable) and only imports its SDK lazily when *called*.
#
# Called by the family worker factory as:
#     make_worker(*, inference_model, backend, sdk_clients, reporting_delegate)
# where ``sdk_clients`` is the process-wide ``SdkClientRegistry`` (for client
# caching) and ``reporting_delegate`` is the per-call reporting delegate.
MakeWorkerFn: TypeAlias = Callable[..., InferenceWorkerAbstract]


class CheckLLMRequestFn(Protocol):
    """The checks the LLM worker a backend builds applies to a request before calling its provider.

    A backend plugin registers one beside the ``make_worker`` of an LLM sdk, and bundle validation calls it
    with the spec of the model a pipe's setting resolves to, so a setting the worker would refuse is refused
    when the method loads, before a run spends anything. Like ``make_worker`` it is import-light to
    reference and imports its worker only when called; it builds no SDK client. It delegates to the
    worker class's own ``check_request``, the check the worker runs before every call, so the two never
    disagree. An LLM sdk that registers none is checked against ``LLMWorkerAbstract.check_request``, the
    rule every worker shares.

    A refusal is an ``LLMCapabilityError``, and a validation verdict shows it to whoever wrote the setting.
    A built-in backend's refusal is shown with the model named by its deck handle, since this library writes
    those messages. An external plugin's refusal is shown by the sentence its code renders, since its own
    message may name what the plugin keeps private; that message rides the operator's diagnostics alone.
    """

    def __call__(self, *, inference_model: "InferenceModelSpec", job_params: "LLMJobParams", is_structured: bool) -> None: ...


@dataclass(frozen=True)
class LLMRequestCheck:
    """A registered request check, and whether a built-in plugin registered it, which decides how its refusals are shown."""

    check: CheckLLMRequestFn
    is_builtin: bool


def require_sdk(*, spec: str | Sequence[str], extra: str, msg: str, dependency_name: str | None = None) -> None:
    """Raise ``MissingDependencyError`` if any of ``spec`` is not importable.

    The DRY replacement for the repeated ``find_spec(...) is None`` guard that
    used to sit in every dispatch arm. Called *inside* ``make_worker`` so a
    missing optional extra fails when the backend is actually used, not at boot.

    - ``spec``: the import name(s) to probe (e.g. ``"anthropic"`` or
      ``["boto3", "aiobotocore"]`` when several are required together).
    - ``dependency_name``: the human-facing package name shown in the error;
      defaults to the joined names of the *missing* specs only (override when the
      import name differs from the distribution name, e.g. spec
      ``"google.genai"`` / dependency ``"google-genai"``).
    - ``extra``: the pip extra to install (drives the ``pipelex[<extra>]`` hint).
    """
    specs = [spec] if isinstance(spec, str) else list(spec)
    missing: list[str] = []
    for one_spec in specs:
        try:
            if importlib.util.find_spec(one_spec) is None:
                missing.append(one_spec)
        except ModuleNotFoundError:
            # ``find_spec`` imports the parent of a dotted spec (e.g. ``google`` for
            # ``google.genai``); an entirely absent parent raises ModuleNotFoundError
            # rather than returning None, so treat that as "missing" too.
            missing.append(one_spec)
    if missing:
        # Name only the specs that are actually absent, so a user who already has
        # one of several required SDKs is not told to (re)install it.
        raise MissingDependencyError(dependency_name or ",".join(missing), extra, msg)


def require_extra(*, extra: str, msg: str) -> None:
    """Raise ``MissingDependencyError`` if a package of pipelex's ``extra`` is absent, or at a version the extra refuses.

    For a built-in backend that needs more than an importable SDK. An extra's versions bind only the install that names
    it, so a package installed apart from it, or left behind by an upgrade of pipelex alone, can be too old for the
    worker. The versions are read from pipelex's own metadata, so they are written once, in its ``pyproject.toml``.
    """
    unmet: list[str] = []
    for line in importlib.metadata.requires(get_package_name()) or []:
        requirement = Requirement(line)
        marker = requirement.marker
        if marker is None or marker.evaluate({"extra": ""}) or not marker.evaluate({"extra": extra}):
            continue
        try:
            installed_version = importlib.metadata.version(requirement.name)
        except importlib.metadata.PackageNotFoundError:
            unmet.append(f"{requirement.name}{requirement.specifier}")
            continue
        if not requirement.specifier.contains(installed_version, prereleases=True):
            unmet.append(f"{requirement.name}{requirement.specifier}")
    if unmet:
        raise MissingDependencyError(", ".join(unmet), extra, msg)


@dataclass(frozen=True)
class ReasoningLevelVocabulary:
    """The reasoning levels an LLM worker sends a model declaring `reasoning_levels`, and the thinking mode it sends them in.

    A worker reads a model's `reasoning_levels` in one thinking mode only: the OpenAI and Mistral workers send an effort to a manual
    model, the Google worker a thinking level to an adaptive one, and a model in any other mode never has its levels read.
    """

    levels: frozenset[str]
    thinking_mode: ThinkingMode


class InferenceBackendRegistry:
    """Read view over the inference backends contributed by discovered plugins.

    Keyed by ``(family, sdk)``. Built once at boot from the registrar's
    accumulated backends and stored on the hub; the family worker factories look
    up their ``make_worker`` here instead of branching on a ``match`` over SDK
    strings.
    """

    def __init__(
        self,
        backends: dict[tuple[InferenceFamily, str], MakeWorkerFn],
        llm_request_checks: dict[str, LLMRequestCheck] | None = None,
        llm_reasoning_levels: dict[str, ReasoningLevelVocabulary] | None = None,
    ):
        self._backends: dict[tuple[InferenceFamily, str], MakeWorkerFn] = dict(backends)
        self._llm_request_checks: dict[str, LLMRequestCheck] = dict(llm_request_checks or {})
        self._llm_reasoning_levels: dict[str, ReasoningLevelVocabulary] = dict(llm_reasoning_levels or {})

    def lookup(self, *, family: InferenceFamily, sdk: str, model: str) -> MakeWorkerFn:
        """The `make_worker` a plugin registered for `(family, sdk)`.

        Args:
            family: The inference family of the worker to build.
            sdk: The sdk the model deck names for the model.
            model: The deck's handle for the model the worker is built for, which a miss names beside the family's model type.

        Raises:
            InferenceBackendNotFoundError: No plugin registered a backend for `(family, sdk)`, so no backend serves the model.
        """
        make_worker = self._backends.get((family, sdk))
        if make_worker is None:
            raise InferenceBackendNotFoundError(family=family, sdk=sdk, model=model, model_type=family.model_type)
        return make_worker

    def lookup_llm_request_check(self, *, sdk: str) -> LLMRequestCheck | None:
        """The request check the LLM backend serving `sdk` registered, `None` when it registered none."""
        return self._llm_request_checks.get(sdk)

    def lookup_llm_reasoning_levels(self, *, sdk: str) -> ReasoningLevelVocabulary | None:
        """The reasoning levels the LLM backend serving `sdk` registered as the ones its worker sends, `None` when it registered none."""
        return self._llm_reasoning_levels.get(sdk)

    def refuse_unread_reasoning_levels(self, *, model_specs: Iterable["InferenceModelSpec"]) -> None:
        """Refuse a model whose `reasoning_levels` its sdk's worker would ignore, or could not send.

        A declaration is read only by an LLM worker whose backend registered the levels it sends, and only for a model in
        the thinking mode that worker sends them in, so one on any other model would be silently ignored, and one naming a
        level that worker has no word for would fail the first request that clamps to it. A model whose sdk no plugin
        registered is left to the run, which says its backend is missing.

        Raises:
            InferenceBackendLibraryError: Naming the model, its backend and its sdk, for the first such model.
        """
        for model_spec in model_specs:
            declared_levels = model_spec.reasoning_levels
            if declared_levels is None:
                continue
            if model_spec.model_type == ModelType.LLM and not self.has(family=InferenceFamily.LLM, sdk=model_spec.sdk):
                continue
            model_desc = f"Model '{model_spec.name}' of backend '{model_spec.backend_name}' declares reasoning_levels {list(declared_levels)}"
            vocabulary = self.lookup_llm_reasoning_levels(sdk=model_spec.sdk) if model_spec.model_type == ModelType.LLM else None
            ignored_tail = "so the declaration would be ignored: remove it from the model's entry in the backend file"
            if vocabulary is None:
                msg = f"{model_desc}, which the worker of its sdk '{model_spec.sdk}' does not read, {ignored_tail}"
                raise InferenceBackendLibraryError(msg, backend_name=model_spec.backend_name)
            if model_spec.thinking_mode != vocabulary.thinking_mode:
                msg = (
                    f"{model_desc}, which the worker of its sdk '{model_spec.sdk}' reads only for a model with "
                    f"thinking_mode={vocabulary.thinking_mode}, and this one has thinking_mode={model_spec.thinking_mode}, {ignored_tail}"
                )
                raise InferenceBackendLibraryError(msg, backend_name=model_spec.backend_name)
            unknown_levels = [level for level in declared_levels if level not in vocabulary.levels]
            if unknown_levels:
                worker_scale = [level for level in REASONING_LEVEL_SCALE if level in vocabulary.levels]
                msg = (
                    f"{model_desc}, which names {unknown_levels}, a level the worker of its sdk '{model_spec.sdk}' has no word for: "
                    f"its levels are {worker_scale}"
                )
                raise InferenceBackendLibraryError(msg, backend_name=model_spec.backend_name)

    def has(self, *, family: InferenceFamily, sdk: str) -> bool:
        return (family, sdk) in self._backends

    def with_family(self, *, family: InferenceFamily, backends: dict[str, MakeWorkerFn]) -> "InferenceBackendRegistry":
        """A copy whose backends of one family are exactly `backends`, keyed by sdk, the other families' kept as they are.

        What a test uses to stand stub workers in for a family, or to remove it, without rebooting the runtime.
        """
        kept = {key: make_worker for key, make_worker in self._backends.items() if key[0] != family}
        kept.update({(family, sdk): make_worker for sdk, make_worker in backends.items()})
        return InferenceBackendRegistry(kept, llm_request_checks=self._llm_request_checks, llm_reasoning_levels=self._llm_reasoning_levels)

    @property
    def keys(self) -> list[tuple[InferenceFamily, str]]:
        return list(self._backends)
