---
title: "pipelex.validation.unused_pipe"
description: "A pipe of the method is never run: what the Pipelex error code pipelex.validation.unused_pipe means, who must act and what to do."
---

# pipelex.validation.unused_pipe

**A pipe of the method is never run**

| | |
|---|---|
| Type | `https://docs.pipelex.com/errors/pipelex.validation.unused_pipe` |
| Family | [`pipelex.validation`](../../index.md#pipelex-validation): What a validation of a method covered, beyond its verdict. |
| [Domain](https://mthds.ai/latest/spec/protocol/#domain-who-must-act) | `method`: the method's author acts, by changing the method |
| [Retry](https://mthds.ai/latest/spec/protocol/#retry) | `no`: repeating the operation fails the same way |
| HTTP status | none (warning) |
| [Tolerated by `??`](https://mthds.ai/latest/language/optionality/#tolerating-a-failure) | not applicable, since no pipe fails with this code |
| Raised as | an item of a validate verdict's `warnings`, which never makes a method invalid |

## What it means

An advisory: a validation dry-runs the method from its entry points, its main pipe and, for a method folder, every pipe its METHODS.toml exports and the main_pipe of each of its bundles, every pipe they can run included, and only those. A pipe that no step, branch or outcome of their trees runs proves nothing about the method, so it is not dry-run, and the method still validates.

## What to do

Call the pipe from a step of the method if it is meant to run, or remove it. Validate it on its own, as the main pipe of a bundle or with `pipelex validate pipe`, to check it anyway.

## Next steps

A warning carries no [step](https://mthds.ai/latest/spec/protocol/#next-steps) of its own, since it is an item of a validate verdict, so its reader takes one of the code's steps: the first when the reader is the domain's actor, the method's author, and the second for any other reader.

| Reader | Kind | Detail |
|---|---|---|
| The domain's actor | `change_method` | Call the pipe '`{pipe}`' from a step the main pipe or an exported pipe runs, export it, or remove it from the method. |
| Any other reader | `contact_owner` | Ask the method's owner whether the pipe '`{pipe}`' is still needed. |

## Detail

The problem's `detail` is written from this template, filled with the occurrence's parameters:

> The pipe '`{pipe}`' is never run by the method's main pipe or by any pipe the method exports, so it was not validated.

## Parameters

Every parameter is present on every occurrence of the code.

| Name | Type | Description |
|---|---|---|
| `pipe` | `identifier` | The pipe neither the main pipe nor an exported pipe runs. |

## See also

- [The MTHDS error registry format](https://mthds.ai/latest/spec/error-registry/), which describes the members of this page
- [Error Codes](../../index.md), every Pipelex code
