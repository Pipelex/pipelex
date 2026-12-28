---
title: "pipelex.deployment.file_input_walk_budget_exceeded"
description: "Finding which steps read the run's file inputs would visit more pipes than this runtime allows: what the Pipelex error code pipelex.deployment.file_input_walk_budget_exceeded means, who must act and what to do."
---

# pipelex.deployment.file_input_walk_budget_exceeded

**Finding which steps read the run's file inputs would visit more pipes than this runtime allows**

| | |
|---|---|
| Type | `https://docs.pipelex.com/errors/pipelex.deployment.file_input_walk_budget_exceeded` |
| Family | [`pipelex.deployment`](../../index.md#pipelex-deployment): The policies of a runner deployment. |
| [Domain](https://mthds.ai/latest/spec/protocol/#domain-who-must-act) | `method`: the method's author acts, by changing the method |
| [Retry](https://mthds.ai/latest/spec/protocol/#retry) | `no`: repeating the operation fails the same way |
| HTTP status | `422` |
| [Tolerated by `??`](https://mthds.ai/latest/language/optionality/#tolerating-a-failure) | no: the run fails, whatever the pipe's output declares |
| Raised as | a problem document, sent as the body of an HTTP response or kept in a run's record |

## What it means

Before a run with file inputs starts, run setup walks the method from its entry pipe to find the steps that will read each file, so that a file no step can read is refused before any model is called. A pipe reached again with the same inputs is visited once, but a method whose steps call shared steps with different inputs at every level makes the walk visit more pipes at every level. The walk depends on the method alone, so a validation walks each pipe it dry-runs whose inputs may hold a file and reports this as its invalid verdict, and a run is refused before any of its inputs is stored. The method is well formed, but this runtime refuses to run it with file inputs.

## What to do

Call fewer shared steps with different inputs at each level of the method. On your own runtime, the budget is `max_file_input_walk_visits` under `[interpreter.method_limits]` in `.pipelex/pipelex.toml`.

## Next steps

A problem carries the [step](https://mthds.ai/latest/spec/protocol/#next-steps) aimed at whoever reads it: the first when its reader is the domain's actor, the method's author, and the second for any other reader.

| Reader | Kind | Detail |
|---|---|---|
| The domain's actor | `change_method` | Call fewer steps from more than one place with different inputs, so that finding the steps reading the run's files visits at most `{budget}` pipes, then run it again. |
| Any other reader | `contact_owner` | Ask the method's owner to simplify how its steps call one another, so that finding the steps reading the run's files visits at most `{budget}` pipes. |

## Detail

The problem's `detail` is written from this template, filled with the occurrence's parameters:

> Finding which steps of `{pipe_ref}` read the run's file inputs would visit more than `{budget}` pipes, the most this runtime visits for one run.

## Parameters

Every parameter is present on every occurrence of the code.

| Name | Type | Description |
|---|---|---|
| `pipe_ref` | `caller_text` | The pipe the run starts from. |
| `budget` | `integer` | The most pipes this runtime visits for one run when it finds which steps read the run's file inputs. |

## See also

- [Library Configuration](../../../configuration/config-technical/library-config.md)
- [The MTHDS error registry format](https://mthds.ai/latest/spec/error-registry/), which describes the members of this page
- [Error Codes](../../index.md), every Pipelex code
