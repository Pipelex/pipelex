---
title: "pipelex.input.image_dimensions_unsupported"
description: "An input image's dimensions are outside what the model reads: what the Pipelex error code pipelex.input.image_dimensions_unsupported means, who must act and what to do."
---

# pipelex.input.image_dimensions_unsupported

**An input image's dimensions are outside what the model reads**

| | |
|---|---|
| Type | `https://docs.pipelex.com/errors/pipelex.input.image_dimensions_unsupported` |
| Family | [`pipelex.input`](../../index.md#pipelex-input): Refusals of a run's input that name a fact no core code carries. |
| [Domain](https://mthds.ai/latest/spec/protocol/#domain-who-must-act) | `input`: the caller acts, by changing the request or its inputs |
| [Retry](https://mthds.ai/latest/spec/protocol/#retry) | `no`: repeating the operation fails the same way |
| HTTP status | `422` |
| [Tolerated by `??`](https://mthds.ai/latest/language/optionality/#tolerating-a-failure) | yes: a pipe whose output is declared `??` and that fails with this code gives an absence that carries the problem |
| Raised as | a problem document, sent as the body of an HTTP response or kept in a run's record |

## What it means

The model reads images whose sides lie between two bounds, and refuses one outside them rather than resizing it, as TypeSafe's Jev models do; the image is refused before any request is sent, so nothing is spent.

## What to do

Resize the image so each side lies between `params.min_side` and `params.max_side` pixels, or send it to a model that reads images of its size, then run the method again.

## Next steps

A problem carries the [step](https://mthds.ai/latest/spec/protocol/#next-steps) aimed at whoever reads it: the first when its reader is the domain's actor, the caller, and the second for any other reader.

| Reader | Kind | Detail |
|---|---|---|
| The domain's actor | `change_input` | Resize the image of the input '`{input}`' so each side is between `{min_side}` and `{max_side}` pixels, or give it to a model that reads it, then send the request again. |
| Any other reader | `change_input` | Pass this to the caller, who must resize the image of the input '`{input}`' to between `{min_side}` and `{max_side}` pixels a side. |

## Detail

The problem's `detail` is written from this template, filled with the occurrence's parameters:

> The model '`{model}`' reads images of `{min_side}` to `{max_side}` pixels a side, and the image of the input '`{input}`' is `{width}`×`{height}` pixels.

## Parameters

Every parameter is present on every occurrence of the code.

| Name | Type | Description |
|---|---|---|
| `input` | `identifier` | The input the image came from. |
| `model` | `identifier` | The model the image would be sent to. |
| `width` | `integer` | The image's width, in pixels. |
| `height` | `integer` | The image's height, in pixels. |
| `min_side` | `integer` | The fewest pixels the model reads on each side. |
| `max_side` | `integer` | The most pixels the model reads on each side. |

## See also

- [Judgment](../../../features/judgment.md)
- [The MTHDS error registry format](https://mthds.ai/latest/spec/error-registry/), which describes the members of this page
- [Error Codes](../../index.md), every Pipelex code
