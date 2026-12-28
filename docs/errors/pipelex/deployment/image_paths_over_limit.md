---
title: "pipelex.deployment.image_paths_over_limit"
description: "A structure a template reads holds more image fields than this runtime analyzes: what the Pipelex error code pipelex.deployment.image_paths_over_limit means, who must act and what to do."
---

# pipelex.deployment.image_paths_over_limit

**A structure a template reads holds more image fields than this runtime analyzes**

| | |
|---|---|
| Type | `https://docs.pipelex.com/errors/pipelex.deployment.image_paths_over_limit` |
| Family | [`pipelex.deployment`](../../index.md#pipelex-deployment): The policies of a runner deployment. |
| [Domain](https://mthds.ai/latest/spec/protocol/#domain-who-must-act) | `method`: the method's author acts, by changing the method |
| [Retry](https://mthds.ai/latest/spec/protocol/#retry) | `no`: repeating the operation fails the same way |
| HTTP status | `422` |
| [Tolerated by `??`](https://mthds.ai/latest/language/optionality/#tolerating-a-failure) | no: the run fails, whatever the pipe's output declares |
| Raised as | a problem document, sent as the body of an HTTP response or kept in a run's record |

## What it means

A template that reads a structure is analyzed for the images it reaches, so that they are sent to the model beside the prompt. Each place a nested structure is held counts its image fields again, so a structure whose every level holds the level below more than once holds a number of image fields that doubles with each level. The method is valid, but this runtime refuses to build a pipe whose template reads a structure holding more image fields than its bound.

## What to do

Hold the images in lists rather than in separate fields, or nest the structures less. On your own runtime, the bound is `max_nested_image_paths` under `[interpreter.method_limits]` in `.pipelex/pipelex.toml`.

## Next steps

A problem carries the [step](https://mthds.ai/latest/spec/protocol/#next-steps) aimed at whoever reads it: the first when its reader is the domain's actor, the method's author, and the second for any other reader.

| Reader | Kind | Detail |
|---|---|---|
| The domain's actor | `change_method` | Hold the images of '`{structure}`' in lists rather than in separate fields, so that it holds at most `{limit}` image fields at any depth, then run it again. |
| Any other reader | `contact_owner` | Ask the method's owner to hold the images of '`{structure}`' in lists rather than in separate fields. |

## Detail

The problem's `detail` is written from this template, filled with the occurrence's parameters:

> The structure '`{structure}`' holds more than `{limit}` image fields, the most this runtime analyzes for a template reading it.

## Parameters

Every parameter is present on every occurrence of the code.

| Name | Type | Description |
|---|---|---|
| `structure` | `identifier` | The structure class holding too many image fields. |
| `limit` | `integer` | The most image fields this runtime analyzes for one structure. |

## See also

- [Library Configuration](../../../configuration/config-technical/library-config.md)
- [The MTHDS error registry format](https://mthds.ai/latest/spec/error-registry/), which describes the members of this page
- [Error Codes](../../index.md), every Pipelex code
