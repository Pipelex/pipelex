---
title: "pipelex.deployment.dry_run_mock_text_budget_exceeded"
description: "A dry run of the method would build more mock text than this runtime allows: what the Pipelex error code pipelex.deployment.dry_run_mock_text_budget_exceeded means, who must act and what to do."
---

# pipelex.deployment.dry_run_mock_text_budget_exceeded

**A dry run of the method would build more mock text than this runtime allows**

| | |
|---|---|
| Type | `https://docs.pipelex.com/errors/pipelex.deployment.dry_run_mock_text_budget_exceeded` |
| Family | [`pipelex.deployment`](../../index.md#pipelex-deployment): The policies of a runner deployment. |
| [Domain](https://mthds.ai/latest/spec/protocol/#domain-who-must-act) | `method`: the method's author acts, by changing the method |
| [Retry](https://mthds.ai/latest/spec/protocol/#retry) | `no`: repeating the operation fails the same way |
| HTTP status | `422` |
| [Tolerated by `??`](https://mthds.ai/latest/language/optionality/#tolerating-a-failure) | no: the run fails, whatever the pipe's output declares |
| Raised as | a problem document, sent as the body of an HTTP response or kept in a run's record |

## What it means

A validation dry-runs the method, building a mock value for every field of every object it mocks. A text field that states a min_length gets a mock text at least that long, so a method whose concepts hold long texts, nested in other concepts or in lists, makes one dry run build a great deal of text. The steps taken to draw texts from the patterns of its fields are held to the same number. The method is valid, but this runtime refuses to finish its dry run once the mock text it built would pass the budget. The budget covers one in-process validation or dry run, its mock inputs and its pipes together; a distributed dry run counts each of its worker activities against a budget of its own.

## What to do

Ask for shorter texts across the method: a smaller min_length on the text fields of the concepts it builds, or fewer of those objects in lists. When it is the draws from patterns that pass the budget, write simpler patterns or give their fields examples. On your own runtime, the budget is `max_dry_run_mock_text_characters` under `[interpreter.method_limits]` in `.pipelex/pipelex.toml`.

## Next steps

A problem carries the [step](https://mthds.ai/latest/spec/protocol/#next-steps) aimed at whoever reads it: the first when its reader is the domain's actor, the method's author, and the second for any other reader.

| Reader | Kind | Detail |
|---|---|---|
| The domain's actor | `change_method` | Ask for shorter texts across the method, such as a smaller min_length on the text fields of the concepts it builds many of, so that a dry run builds at most `{budget}` characters of mock text, then run it again. |
| Any other reader | `contact_owner` | Ask the method's owner to ask for shorter texts across the method, so that a dry run builds at most `{budget}` characters of mock text. |

## Detail

The problem's `detail` is written from this template, filled with the occurrence's parameters:

> A dry run of the method would build more than `{budget}` characters of mock text in all, the most this runtime builds for one dry run, when it reached `{slot}`.

## Parameters

Every parameter is present on every occurrence of the code.

| Name | Type | Description |
|---|---|---|
| `slot` | `caller_text` | What the dry run was building when it passed the budget, such as a dry run's mock text. |
| `budget` | `integer` | The most characters of mock text this runtime builds for one dry run. |

## See also

- [Library Configuration](../../../configuration/config-technical/library-config.md)
- [The MTHDS error registry format](https://mthds.ai/latest/spec/error-registry/), which describes the members of this page
- [Error Codes](../../index.md), every Pipelex code
