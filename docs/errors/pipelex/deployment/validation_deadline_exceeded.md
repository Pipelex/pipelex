---
title: "pipelex.deployment.validation_deadline_exceeded"
description: "The dry runs of a validation of the method took longer than this runtime allows: what the Pipelex error code pipelex.deployment.validation_deadline_exceeded means, who must act and what to do."
---

# pipelex.deployment.validation_deadline_exceeded

**The dry runs of a validation of the method took longer than this runtime allows**

| | |
|---|---|
| Type | `https://docs.pipelex.com/errors/pipelex.deployment.validation_deadline_exceeded` |
| Family | [`pipelex.deployment`](../../index.md#pipelex-deployment): The policies of a runner deployment. |
| [Domain](https://mthds.ai/latest/spec/protocol/#domain-who-must-act) | `method`: the method's author acts, by changing the method |
| [Retry](https://mthds.ai/latest/spec/protocol/#retry) | `no`: repeating the operation fails the same way |
| HTTP status | `422` |
| [Tolerated by `??`](https://mthds.ai/latest/language/optionality/#tolerating-a-failure) | no: the run fails, whatever the pipe's output declares |
| Raised as | a problem document, sent as the body of an HTTP response or kept in a run's record |

## What it means

A validation dry-runs every pipe of the method, and the dry run that draws the method's graph, on mock inputs. A dry run calls no model, so a method of ordinary size validates in a few seconds, but a method whose every level runs the level below several times makes its dry runs start many pipe runs. This runtime stops the dry runs of one validation at a deadline and refuses the validation. The time the dry runs may spend searching their mock values for the patterns the method states has a limit of its own, shorter, and a validation past it is refused the same way, `limit` then stating that one. A run of the method has no such deadline.

## What to do

Restructure the method so that its dry runs start fewer pipe runs, such as a batch over a list in place of steps that repeat the same pipe. When a few seconds are the limit, rewrite the `pattern` that takes long to search so that each character can match only one way. On your own runtime, the deadline is `max_validation_dry_run_seconds`, and the limit of the searches `max_method_load_pattern_search_seconds`, under `[interpreter.method_limits]` in `.pipelex/pipelex.toml`.

## Next steps

A problem carries the [step](https://mthds.ai/latest/spec/protocol/#next-steps) aimed at whoever reads it: the first when its reader is the domain's actor, the method's author, and the second for any other reader.

| Reader | Kind | Detail |
|---|---|---|
| The domain's actor | `change_method` | Make the method's dry runs lighter, such as with fewer steps or branches that each run the level below again, so that its validation's dry runs end within `{limit}` seconds, or rewrite a `pattern` that takes long to search, then validate it again. |
| Any other reader | `contact_owner` | Ask the method's owner to make the method's dry runs lighter, or to rewrite a `pattern` that takes long to search, so that they end within `{limit}` seconds. |

## Detail

The problem's `detail` is written from this template, filled with the occurrence's parameters:

> The dry runs of the method's validation, or their pattern searches, ran past the `{limit}` seconds this runtime gives them in one validation.

## Parameters

Every parameter is present on every occurrence of the code.

| Name | Type | Description |
|---|---|---|
| `limit` | `seconds` | The most time this runtime gives one validation's dry runs, or their pattern searches. |

## See also

- [Library Configuration](../../../configuration/config-technical/library-config.md)
- [The MTHDS error registry format](https://mthds.ai/latest/spec/error-registry/), which describes the members of this page
- [Error Codes](../../index.md), every Pipelex code
