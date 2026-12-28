---
title: "pipelex.deployment.loop_turn_limit_exceeded"
description: "A run went round a loop of the method more times than this runtime allows: what the Pipelex error code pipelex.deployment.loop_turn_limit_exceeded means, who must act and what to do."
---

# pipelex.deployment.loop_turn_limit_exceeded

**A run went round a loop of the method more times than this runtime allows**

| | |
|---|---|
| Type | `https://docs.pipelex.com/errors/pipelex.deployment.loop_turn_limit_exceeded` |
| Family | [`pipelex.deployment`](../../index.md#pipelex-deployment): The policies of a runner deployment. |
| [Domain](https://mthds.ai/latest/spec/protocol/#domain-who-must-act) | `method`: the method's author acts, by changing the method |
| [Retry](https://mthds.ai/latest/spec/protocol/#retry) | `no`: repeating the operation fails the same way |
| HTTP status | `422` |
| [Tolerated by `??`](https://mthds.ai/latest/language/optionality/#tolerating-a-failure) | no: the run fails, whatever the pipe's output declares |
| Raised as | a problem document, sent as the body of an HTTP response or kept in a run's record |

## What it means

A pipe that a run starts again while it is still running below itself, such as a sequence whose condition runs that sequence again, makes a loop, and each time the run starts it again is one more turn. A method may loop when a condition gives the loop a way out, but the run is refused the turn past this runtime's limit, so a loop whose condition never chooses its way out stops.

## What to do

Check the condition that should leave the loop: its expression must choose the outcome leaving the loop within the limit. On your own runtime, the limit is `max_loop_turns` under `[interpreter.pipe_run]` in `.pipelex/pipelex.toml`; a host such as a hosted plane may set its own for each run.

## Next steps

A problem carries the [step](https://mthds.ai/latest/spec/protocol/#next-steps) aimed at whoever reads it: the first when its reader is the domain's actor, the method's author, and the second for any other reader.

| Reader | Kind | Detail |
|---|---|---|
| The domain's actor | `change_method` | Make the condition of the loop through '`{pipe}`' leave it within `{limit}` turns, then run it again. |
| Any other reader | `contact_owner` | Ask the method's owner to make the loop through '`{pipe}`' leave within `{limit}` turns. |

## Detail

The problem's `detail` is written from this template, filled with the occurrence's parameters:

> The run went round the loop through the pipe '`{pipe}`' more than `{limit}` times, the most this runtime allows for one loop.

## Parameters

Every parameter is present on every occurrence of the code.

| Name | Type | Description |
|---|---|---|
| `pipe` | `identifier` | The pipe the loop starts and ends at, started once more than the limit allows. |
| `loop` | list of `identifier` | The pipes around the loop, in the order the run started them, from the pipe back to itself. |
| `turns` | `integer` | The turn of the loop the run would have started. |
| `limit` | `integer` | The most turns this runtime allows a run to take round one loop. |

## See also

- [Pipe Run Configuration](../../../configuration/config-practical/pipe-run-config.md)
- [The MTHDS error registry format](https://mthds.ai/latest/spec/error-registry/), which describes the members of this page
- [Error Codes](../../index.md), every Pipelex code
