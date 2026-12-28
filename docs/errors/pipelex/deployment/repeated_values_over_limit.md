---
title: "pipelex.deployment.repeated_values_over_limit"
description: "A value of the run repeats its shared parts more than this runtime writes out: what the Pipelex error code pipelex.deployment.repeated_values_over_limit means, who must act and what to do."
---

# pipelex.deployment.repeated_values_over_limit

**A value of the run repeats its shared parts more than this runtime writes out**

| | |
|---|---|
| Type | `https://docs.pipelex.com/errors/pipelex.deployment.repeated_values_over_limit` |
| Family | [`pipelex.deployment`](../../index.md#pipelex-deployment): The policies of a runner deployment. |
| [Domain](https://mthds.ai/latest/spec/protocol/#domain-who-must-act) | `method`: the method's author acts, by changing the method |
| [Retry](https://mthds.ai/latest/spec/protocol/#retry) | `no`: repeating the operation fails the same way |
| HTTP status | `422` |
| [Tolerated by `??`](https://mthds.ai/latest/language/optionality/#tolerating-a-failure) | no: the run fails, whatever the pipe's output declares |
| Raised as | a problem document, sent as the body of an HTTP response or kept in a run's record |

## What it means

A value a run builds may hold the same part in several places: a `PipeCompose` field written `{ from = "x" }` holds the very value `x` names, so two fields reading one input share it. The run holds that part once, but writing the value out, as a response, a stored result or a step of the run's graph, writes it again wherever it is reached. A method whose steps each copy the previous step's value into several fields doubles what is written at every step while the run holds almost nothing, so this runtime counts what writing a value out would repeat and refuses the value, and the run, once that passes its limit. A value that shares nothing is never refused, however large.

## What to do

Copy a shared value into fewer places, or stop a chain of steps that each copy the previous value into several fields. On your own runtime, the limits are `max_repeated_values` and `max_repeated_characters` under `[interpreter.method_limits]` in `.pipelex/pipelex.toml`.

## Next steps

A problem carries the [step](https://mthds.ai/latest/spec/protocol/#next-steps) aimed at whoever reads it: the first when its reader is the domain's actor, the method's author, and the second for any other reader.

| Reader | Kind | Detail |
|---|---|---|
| The domain's actor | `change_method` | Change the method so that `{slot}` copies a shared value into fewer places, such as fewer fields reading one input with `from`, or fewer steps each doubling the last one's value, then run it again. |
| Any other reader | `contact_owner` | Ask the method's owner to change the method so that `{slot}` copies a shared value into fewer places. |

## Detail

The problem's `detail` is written from this template, filled with the occurrence's parameters:

> Written out, `{slot}` would repeat more than `{limit}` `{unit}` of the parts it shares, the most this runtime writes out.

## Parameters

Every parameter is present on every occurrence of the code.

| Name | Type | Description |
|---|---|---|
| `slot` | `caller_text` | The value that would repeat too much once written out, such as the output of the pipe 'combine' or the run's values. |
| `unit` | one of `values`, `characters` | What is counted: the values written (each object, list, field value or list item), or the characters of their text. |
| `limit` | `integer` | The most values, or characters, this runtime writes out beyond the distinct parts a value holds. |

## See also

- [Library Configuration](../../../configuration/config-technical/library-config.md)
- [The MTHDS error registry format](https://mthds.ai/latest/spec/error-registry/), which describes the members of this page
- [Error Codes](../../index.md), every Pipelex code
