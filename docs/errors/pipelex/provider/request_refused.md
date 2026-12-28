---
title: "pipelex.provider.request_refused"
description: "The provider refused the request: what the Pipelex error code pipelex.provider.request_refused means, who must act and what to do."
---

# pipelex.provider.request_refused

**The provider refused the request**

| | |
|---|---|
| Type | `https://docs.pipelex.com/errors/pipelex.provider.request_refused` |
| Family | [`pipelex.provider`](../../index.md#pipelex-provider): Refusals of an inference provider that no core code describes. |
| [Domain](https://mthds.ai/latest/spec/protocol/#domain-who-must-act) | `runtime`: nobody could have acted beforehand, so whoever made the call waits, retries or reports the problem |
| [Retry](https://mthds.ai/latest/spec/protocol/#retry) | `no`: repeating the operation fails the same way |
| HTTP status | `502` |
| [Tolerated by `??`](https://mthds.ai/latest/language/optionality/#tolerating-a-failure) | yes: a pipe whose output is declared `??` and that fails with this code gives an absence that carries the problem |
| Raised as | a problem document, sent as the body of an HTTP response or kept in a run's record |

## What it means

The inference provider answered the request with an HTTP 400, and nothing in its answer matches a refusal the runtime recognizes, such as inputs over what the model can read, a file over the provider's size limit or a content policy. The request the runtime built may be at fault, and so may a setting or an input of the method, so the failure is reported to whoever runs the runtime. The same request would be refused again.

## What to do

Report the problem to whoever runs the runtime, with its `pipeline_run_id` when it has one. If you run the runtime, read the provider's own words in `diagnostics.provider.message`, which only the operator's view of the problem carries.

## Next steps

A problem carries the [step](https://mthds.ai/latest/spec/protocol/#next-steps) aimed at whoever reads it: the first when its reader is the domain's actor, whoever made the call, and the second for any other reader.

| Reader | Kind | Detail |
|---|---|---|
| The domain's actor | `report` | Report this to whoever runs the runtime, who can read the provider's own reason. |
| Any other reader | `report` | Report this to whoever runs the runtime, who can read the provider's own reason. |

## Detail

The problem's `detail` is written from this template, filled with the occurrence's parameters:

> The provider refused the request made to the model '`{model}`', for a reason the runtime does not recognize.

## Parameters

A parameter is present on every occurrence of the code unless it is marked optional, and one marked operator-only reaches only whoever runs the runtime, never a caller.

| Name | Type | Description |
|---|---|---|
| `model` | `identifier` | The model the request was made to. |
| `provider` | `identifier` (optional) | The provider that refused the request, when it is known. |

## See also

- [Error Model](../../../under-the-hood/error-model.md)
- [The MTHDS error registry format](https://mthds.ai/latest/spec/error-registry/), which describes the members of this page
- [Error Codes](../../index.md), every Pipelex code
