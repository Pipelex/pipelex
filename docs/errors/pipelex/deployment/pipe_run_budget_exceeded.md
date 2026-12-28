---
title: "pipelex.deployment.pipe_run_budget_exceeded"
description: "A run of the method would start more pipe runs than this runtime allows: what the Pipelex error code pipelex.deployment.pipe_run_budget_exceeded means, who must act and what to do."
---

# pipelex.deployment.pipe_run_budget_exceeded

**A run of the method would start more pipe runs than this runtime allows**

| | |
|---|---|
| Type | `https://docs.pipelex.com/errors/pipelex.deployment.pipe_run_budget_exceeded` |
| Family | [`pipelex.deployment`](../../index.md#pipelex-deployment): The policies of a runner deployment. |
| [Domain](https://mthds.ai/latest/spec/protocol/#domain-who-must-act) | `method`: the method's author acts, by changing the method |
| [Retry](https://mthds.ai/latest/spec/protocol/#retry) | `no`: repeating the operation fails the same way |
| HTTP status | `422` |
| [Tolerated by `??`](https://mthds.ai/latest/language/optionality/#tolerating-a-failure) | no: the run fails, whatever the pipe's output declares |
| Raised as | a problem document, sent as the body of an HTTP response or kept in a run's record |

## What it means

Every pipe a run reaches is a pipe run, and a controller whose steps or branches each run the level below again multiplies them: a method whose every level runs the level below twice starts a number of pipe runs that doubles with each level. The method is valid, but this runtime refuses to start a pipe run past its budget for one run, a dry run and a validation's dry runs included.

## What to do

Restructure the method so that it starts fewer pipe runs, such as a batch over a list in place of steps that repeat the same pipe. On your own runtime, the budget is `max_pipe_runs` under `[interpreter.pipe_run]` in `.pipelex/pipelex.toml`.

## Next steps

A problem carries the [step](https://mthds.ai/latest/spec/protocol/#next-steps) aimed at whoever reads it: the first when its reader is the domain's actor, the method's author, and the second for any other reader.

| Reader | Kind | Detail |
|---|---|---|
| The domain's actor | `change_method` | Make the method start at most `{budget}` pipe runs, such as with fewer steps or branches that each run the level below again, then run it again. |
| Any other reader | `contact_owner` | Ask the method's owner to make the method start at most `{budget}` pipe runs. |

## Detail

The problem's `detail` is written from this template, filled with the occurrence's parameters:

> A run of the method would start more than `{budget}` pipe runs in all, the most this runtime starts for one run, when it reached the pipe '`{pipe}`'.

## Parameters

Every parameter is present on every occurrence of the code.

| Name | Type | Description |
|---|---|---|
| `pipe` | `identifier` | The pipe whose run would have passed the budget. |
| `budget` | `integer` | The most pipe runs this runtime starts for one run. |

## See also

- [Pipe Run Configuration](../../../configuration/config-practical/pipe-run-config.md)
- [The MTHDS error registry format](https://mthds.ai/latest/spec/error-registry/), which describes the members of this page
- [Error Codes](../../index.md), every Pipelex code
