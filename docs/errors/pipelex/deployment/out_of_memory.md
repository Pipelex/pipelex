---
title: "pipelex.deployment.out_of_memory"
description: "The runtime ran out of memory: what the Pipelex error code pipelex.deployment.out_of_memory means, who must act and what to do."
---

# pipelex.deployment.out_of_memory

**The runtime ran out of memory**

| | |
|---|---|
| Type | `https://docs.pipelex.com/errors/pipelex.deployment.out_of_memory` |
| Family | [`pipelex.deployment`](../../index.md#pipelex-deployment): The policies of a runner deployment. |
| [Domain](https://mthds.ai/latest/spec/protocol/#domain-who-must-act) | `runtime`: nobody could have acted beforehand, so whoever made the call waits, retries or reports the problem |
| [Retry](https://mthds.ai/latest/spec/protocol/#retry) | `yes`: repeating the operation may succeed, after `retry_after` seconds when the problem gives it |
| HTTP status | `503` |
| [Tolerated by `??`](https://mthds.ai/latest/language/optionality/#tolerating-a-failure) | yes: a pipe whose output is declared `??` and that fails with this code gives an absence that carries the problem |
| Raised as | a problem document, sent as the body of an HTTP response or kept in a run's record |

## What it means

Pipelex does some work in a process of its own, such as reading a PDF. The machine or the container ran out of memory, and the system stopped that process. The runtime itself goes on, and so does the work of its other callers.

## What to do

Run the method again. If it fails the same way each time, the document needs more memory than the runtime has: use a lighter one, such as the same PDF split into parts, or give the runtime's machine or container more memory.

## Next steps

A problem carries the [step](https://mthds.ai/latest/spec/protocol/#next-steps) aimed at whoever reads it: the first when its reader is the domain's actor, whoever made the call, and the second for any other reader.

| Reader | Kind | Detail |
|---|---|---|
| The domain's actor | `retry` | Run the method again, since the memory may have been taken by other work. |
| Any other reader | `retry` | Run the method again, since the memory may have been taken by other work. |

## Detail

The problem's `detail` is written from this template, filled with the occurrence's parameters:

> The runtime ran out of memory while it did a piece of work ('`{place}`'), which was stopped.

## Parameters

Every parameter is present on every occurrence of the code.

| Name | Type | Description |
|---|---|---|
| `place` | `identifier` | The work that was stopped, by the name Pipelex gives it, such as 'pdf_reading_process'. |

## See also

- [Capping the memory of a process](../../../under-the-hood/work-policy-plugins.md#capping-the-memory-of-a-process)
- [The MTHDS error registry format](https://mthds.ai/latest/spec/error-registry/), which describes the members of this page
- [Error Codes](../../index.md), every Pipelex code
