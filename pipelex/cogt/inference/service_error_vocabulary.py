"""The error codes an inference service emits on its own, contributed by the plugin that speaks to it.

A gateway or a hosted inference service may refuse a request itself, before any provider sees it,
under codes of its own: a request over its size limit, a file reference it cannot resolve, a model it
does not route. Those refusals arrive on statuses the status ladder reads as a provider rejecting the
prompt, so without their codes a caller who has a reference to fix or a deployment to report is told
to revise their inputs.

The codes are the service's wire contract, so the plugin that speaks to the service owns them: it
contributes each code with the category it falls in, the action it calls for and the advice to render,
through `PluginRegistrar.add_service_error_codes`. Boot freezes the contributions into one
`ServiceErrorVocabulary` on the runtime hub, which `classify_inference_error` consults ahead of the
status ladder and whose matched entry `render_inference_error` renders.

**Matched on the code alone, with no check on the provider.** A request reaches a service through
whichever SDK its protocol calls for, so the reporting provider does not identify the service; the
code does, and a service that contributes codes vouches that no vendor emits into them.

**The facts of a refusal ride the service's error body.** A registry code's sentences are rendered
from its parameters, never from the service's message, so a code such as `input.too_large` names the
input, its size and the limit only when the error is given them. An entry names, in `body_params`,
the field of the service's error section that holds each parameter, and the rendered error is given
the values the body holds. A parameter that is the same on every occurrence of the service's code, such
as the `unit` of an `input.too_large` whose service always counts bytes, the entry states itself, in
`stated_params`.
"""

from collections.abc import Mapping
from typing import Any, Self

from mthds.protocol.problem.registry import CoreCode
from pydantic import BaseModel, ConfigDict, Field, model_validator

from pipelex.cogt.exceptions import INFERENCE_FAILURE_CODES, InferenceErrorCategory
from pipelex.cogt.inference.error_classification import UserActionKind, error_body_sections
from pipelex.errors.error_codes import ErrorCode, error_code_spec
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode

# The parameters the runtime states from what it knows rather than from a service's body: the model handle the
# method named, never a service's own id for it, and the bound the renderer names for a context overflow. The Render
# step states `model`, `model_type` and `reason` for every `model.unavailable`, whichever entry or path reports it.
_PARAMS_THE_RUNTIME_STATES = frozenset({"model", "model_type", "reason", "provider", "pipe"})


def _runtime_owned_params(*, error_code: ErrorCode) -> frozenset[str]:
    """The parameters of `error_code` a body may not fill, because the runtime fills them and would overwrite it."""
    match error_code:
        case CoreCode.MODEL_CONTEXT_EXCEEDED:
            return _PARAMS_THE_RUNTIME_STATES | {"limit"}
        case CoreCode() | PipelexErrorCode():
            return _PARAMS_THE_RUNTIME_STATES


class ServiceErrorCode(BaseModel):
    """One error code a service emits, and what the runtime does about it.

    `detail` is the advice rendered beside the service's own message. It names what the caller, or
    whoever operates the service, should do; the service's message already names the specifics.
    `error_code` is the registry code the rendered error reports, which says who acts and whether a
    retry can succeed: one of the codes an inference failure class declares, and `model.unavailable`
    for an entry flagged `is_model_not_found`, which selects the family's `*ModelNotFoundError` class,
    for a code that means the service does not know the model at all.
    `body_params` maps each parameter of `error_code` the service states in its error body to the
    field holding it, read in the body's `error` section first, then at its top level, where the
    OpenAI client leaves the section's fields; an entry naming a parameter its code does not declare
    is refused when it is built. `stated_params` gives the parameters that are the same on every
    occurrence of the code, by their registry names, such as `unit` for a service whose size refusals
    always count bytes; the body cannot also read them, and they follow the same rules.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    code: str
    category: InferenceErrorCategory = Field(strict=False)
    user_action_kind: UserActionKind = Field(strict=False)
    error_code: ErrorCode
    detail: str
    is_model_not_found: bool = False
    body_params: dict[str, str] = Field(default_factory=dict)
    stated_params: dict[str, str | int] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_error_code(self) -> Self:
        if self.error_code not in INFERENCE_FAILURE_CODES:
            msg = f"Service error code '{self.code}' reports '{self.error_code}', which no inference failure class declares"
            raise ValueError(msg)
        if self.is_model_not_found and self.error_code is not CoreCode.MODEL_UNAVAILABLE:
            msg = f"Service error code '{self.code}' means the model is not found, so it reports 'model.unavailable', not '{self.error_code}'"
            raise ValueError(msg)
        if self.category.is_retryable and not error_code_spec(self.error_code).invites_retry:
            msg = f"Service error code '{self.code}' is {self.category}, so it reports a code that invites a retry, not '{self.error_code}'"
            raise ValueError(msg)
        declared = error_code_spec(self.error_code).param_names
        undeclared = sorted(set(self.body_params) - declared)
        if undeclared:
            msg = f"Service error code '{self.code}' reads {', '.join(undeclared)} from the error body, which '{self.error_code}' does not declare"
            raise ValueError(msg)
        undeclared_stated = sorted(set(self.stated_params) - declared)
        if undeclared_stated:
            msg = f"Service error code '{self.code}' states {', '.join(undeclared_stated)}, which '{self.error_code}' does not declare"
            raise ValueError(msg)
        if (self.body_params or self.stated_params) and self.is_model_not_found:
            msg = (
                f"Service error code '{self.code}' means the model is not found, whose parameters the runtime states, "
                "so it reads none from the body and states none itself"
            )
            raise ValueError(msg)
        runtime_owned = sorted(set(self.body_params) & _runtime_owned_params(error_code=self.error_code))
        if runtime_owned:
            msg = f"Service error code '{self.code}' reads {', '.join(runtime_owned)} from the error body, which the runtime states itself"
            raise ValueError(msg)
        runtime_owned_stated = sorted(set(self.stated_params) & _runtime_owned_params(error_code=self.error_code))
        if runtime_owned_stated:
            msg = f"Service error code '{self.code}' states {', '.join(runtime_owned_stated)}, which the runtime states itself"
            raise ValueError(msg)
        read_and_stated = sorted(set(self.body_params) & set(self.stated_params))
        if read_and_stated:
            msg = f"Service error code '{self.code}' both reads {', '.join(read_and_stated)} from the error body and states it"
            raise ValueError(msg)
        return self

    def params_from_body(self, *, body: Any) -> dict[str, Any]:
        """The parameters of `error_code` the service's error body states, by their registry names.

        A field the body does not hold, or holds as `null` or an empty string, is left out, so the problem renders the sentences
        its code has for the parameters it was given. A value of the wrong type is passed on as it is, and the
        problem builder drops it and logs it, as it does for any raise site.

        Args:
            body: The error body, as the worker's Extract step kept it on `ProviderErrorMetadata.body`.

        Returns:
            The parameters found, by name; empty when the entry reads none or the body is not an object.
        """
        params: dict[str, Any] = {}
        sections = error_body_sections(body)
        for param_name, field_name in self.body_params.items():
            for section in sections:
                value = section.get(field_name)
                if value is not None and value != "":
                    params[param_name] = value
                    break
        return params


class ServiceErrorVocabulary:
    """Every service error code the booted plugins contributed, keyed by code.

    Built once at boot from the registrar, which has already refused a code claimed twice, so a code
    resolves to exactly one entry.
    """

    def __init__(self, codes: Mapping[str, ServiceErrorCode]):
        self._codes: dict[str, ServiceErrorCode] = dict(codes)

    def lookup(self, *, code: str | None) -> ServiceErrorCode | None:
        if code is None:
            return None
        return self._codes.get(code)

    @property
    def codes(self) -> frozenset[str]:
        return frozenset(self._codes)
