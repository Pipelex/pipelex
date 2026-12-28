---
title: "pipelex.deployment.work_refused"
description: "This runtime's work policy refused the work: what the Pipelex error code pipelex.deployment.work_refused means, who must act and what to do."
---

# pipelex.deployment.work_refused

**This runtime's work policy refused the work**

| | |
|---|---|
| Type | `https://docs.pipelex.com/errors/pipelex.deployment.work_refused` |
| Family | [`pipelex.deployment`](../../index.md#pipelex-deployment): The policies of a runner deployment. |
| [Domain](https://mthds.ai/latest/spec/protocol/#domain-who-must-act) | `method`: the method's author acts, by changing the method |
| [Retry](https://mthds.ai/latest/spec/protocol/#retry) | `no`: repeating the operation fails the same way |
| HTTP status | `422` |
| [Tolerated by `??`](https://mthds.ai/latest/language/optionality/#tolerating-a-failure) | no: the run fails, whatever the pipe's output declares |
| Raised as | a problem document, sent as the body of an HTTP response or kept in a run's record |

## What it means

Before work that costs memory or time in proportion to what a method or its inputs ask for, Pipelex asks the work policy of the runtime, which a plugin installed by the runtime's operator answers. The policy refused this work, so it was not done and nothing was spent on it. The method may be valid: the limit is the runtime's, not the language's.

## What to do

Read `params.reason` for the limit the work met, then follow `params.advice`. On your own runtime, the limit is a setting of the plugin that claims the work policy.

## Next steps

A problem carries the [step](https://mthds.ai/latest/spec/protocol/#next-steps) aimed at whoever reads it: the first when its reader is the domain's actor, the method's author, and the second for any other reader.

| Reader | Kind | Detail |
|---|---|---|
| The domain's actor | `change_method` | `{advice}` |
| Any other reader | `contact_owner` | Pass this to the method's owner: `{advice}` |

## Detail

The problem's `detail` is written from this template, filled with the occurrence's parameters:

> This runtime refused work before doing it ('`{place}`'). `{reason}` `{advice}`

## Parameters

Every parameter is present on every occurrence of the code.

| Name | Type | Description |
|---|---|---|
| `place` | `identifier` | The work refused, by the name Pipelex gives the place that asked, such as 'method_package_fetch'. |
| `reason` | `caller_text` | Which limit the work met, in the words of the runtime's work policy. |
| `advice` | `caller_text` | What to change so that the work passes, in the words of the runtime's work policy. |

## See also

- [Work Policy Plugins](../../../under-the-hood/work-policy-plugins.md)
- [The MTHDS error registry format](https://mthds.ai/latest/spec/error-registry/), which describes the members of this page
- [Error Codes](../../index.md), every Pipelex code
