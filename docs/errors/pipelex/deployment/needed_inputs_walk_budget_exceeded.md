---
title: "pipelex.deployment.needed_inputs_walk_budget_exceeded"
description: "Finding the inputs a method's pipes need would take more steps than this runtime allows: what the Pipelex error code pipelex.deployment.needed_inputs_walk_budget_exceeded means, who must act and what to do."
---

# pipelex.deployment.needed_inputs_walk_budget_exceeded

**Finding the inputs a method's pipes need would take more steps than this runtime allows**

| | |
|---|---|
| Type | `https://docs.pipelex.com/errors/pipelex.deployment.needed_inputs_walk_budget_exceeded` |
| Family | [`pipelex.deployment`](../../index.md#pipelex-deployment): The policies of a runner deployment. |
| [Domain](https://mthds.ai/latest/spec/protocol/#domain-who-must-act) | `method`: the method's author acts, by changing the method |
| [Retry](https://mthds.ai/latest/spec/protocol/#retry) | `no`: repeating the operation fails the same way |
| HTTP status | `422` |
| [Tolerated by `??`](https://mthds.ai/latest/language/optionality/#tolerating-a-failure) | no: the run fails, whatever the pipe's output declares |
| Raised as | a problem document, sent as the body of an HTTP response or kept in a run's record |

## What it means

When a method loads, each sequence, parallel and condition is checked against the inputs the pipes it calls need, which this runtime finds by walking those pipes. What a pipe needs is worked out once wherever it is called from, but inside a loop of pipes it depends on which pipes of the loop the walk came through, so a loop is walked again for each of its pipes, and once more for each way in when its pipes call one another in many ways. Every walk made for one method, whichever pipe it starts from, counts its steps against one budget, mostly one for each pipe it looks at and one for each input or stored name it carries from it. The count does not depend on what a run is given, so a validation reports a method past the budget as its invalid verdict, and a run of it is refused before it starts. The method is valid MTHDS, but this runtime refuses to load it. A method of ordinary size takes far fewer steps, loops included.

## What to do

Have fewer pipes of a loop call one another, such as one condition choosing the pipe that starts the loop over, rather than several each calling back into it, and keep the loop short: its steps grow with the square of its length, times the inputs its pipes take and the results they store, so a loop of a few dozen sequences can pass the budget by its length alone. On your own runtime, the budget is `max_needed_inputs_walk_steps` under `[interpreter.method_limits]` in `.pipelex/pipelex.toml`.

## Next steps

A problem carries the [step](https://mthds.ai/latest/spec/protocol/#next-steps) aimed at whoever reads it: the first when its reader is the domain's actor, the method's author, and the second for any other reader.

| Reader | Kind | Detail |
|---|---|---|
| The domain's actor | `change_method` | Make the method's loops of pipes shorter, or have fewer pipes call back into them, so that finding the inputs its pipes need takes at most `{budget}` steps, then run it again. |
| Any other reader | `contact_owner` | Ask the method's owner to make its loops of pipes shorter, or to have fewer pipes call back into them, so that finding the inputs its pipes need takes at most `{budget}` steps. |

## Detail

The problem's `detail` is written from this template, filled with the occurrence's parameters:

> Finding the inputs the pipes of the method need would take more than `{budget}` steps, the most this runtime takes for one method.

## Parameters

Every parameter is present on every occurrence of the code.

| Name | Type | Description |
|---|---|---|
| `budget` | `integer` | The most steps this runtime takes to find the inputs the pipes of one method need. |

## See also

- [Library Configuration](../../../configuration/config-technical/library-config.md)
- [The MTHDS error registry format](https://mthds.ai/latest/spec/error-registry/), which describes the members of this page
- [Error Codes](../../index.md), every Pipelex code
