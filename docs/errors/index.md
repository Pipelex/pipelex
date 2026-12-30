---
title: "Error Codes"
description: "Every Pipelex error code, with its title, domain, retry verdict, HTTP status and whether `??` tolerates it, each linking to its page."
---

# Error Codes

An error code names a situation a runner or a client can meet, and its type URI is the URL of the code's page. A code of the MTHDS standard, such as `input.missing`, is a core code, documented with the standard on [mthds.ai](https://mthds.ai/latest/errors/) at `https://mthds.ai/errors/<code>`. A code that starts with `pipelex.` names a situation the standard leaves to its implementations, and has its page here, at `https://docs.pipelex.com/errors/<code>`. Each page says what its code means, who must act and what to do, and gives the code's steps, parameters and templates. The last column says whether the output marker [`??`](https://mthds.ai/latest/language/optionality/#tolerating-a-failure) tolerates a failure with the code.

These pages are generated from the Pipelex error registry, which follows the [MTHDS error registry format](https://mthds.ai/latest/spec/error-registry/) under the `pipelex` prefix the core registry registers to Pipelex. The registry is published with every Pipelex release, as the release asset `pipelex-error-registry.json` on [GitHub](https://github.com/Pipelex/pipelex/releases) and inside the `pipelex` package. This is version `0.152.0` of the registry. [The Error Registry](../contribute/error-registry.md) describes how it is maintained.

Every Pipelex error carries a code, one of these or a core code: its problem document names it as `code`, and its `type` is the code's page. The [Error Model](../under-the-hood/error-model.md#error-codes-and-the-pipelex-error-registry) describes how an error class declares the code it raises.

## pipelex.billing { #pipelex-billing }

Credit and subscriptions: what an organization's plan and balance allow.

| Code | Title | Domain | Retry | Status | `??` tolerates it |
|---|---|---|---|---|---|
| [`pipelex.billing.plan_limit`](pipelex/billing/plan_limit.md) | The account's plan does not allow this | `account` | `no` | `409` | no |
| [`pipelex.billing.credit_exhausted`](pipelex/billing/credit_exhausted.md) | The organization is out of credit | `account` | `no` | `402` | yes |
| [`pipelex.billing.subscription_conflict`](pipelex/billing/subscription_conflict.md) | The subscription's state does not allow this | `account` | `no` | `409` | no |
| [`pipelex.billing.plan_refused`](pipelex/billing/plan_refused.md) | The plan's rules refuse this change | `input` | `no` | `409` | no |

## pipelex.org { #pipelex-org }

Organizations, their members, their API keys and their promo codes.

| Code | Title | Domain | Retry | Status | `??` tolerates it |
|---|---|---|---|---|---|
| [`pipelex.org.required`](pipelex/org/required.md) | An organization is required | `account` | `no` | `403` | no |
| [`pipelex.org.mismatch`](pipelex/org/mismatch.md) | The reference belongs to another organization | `input` | `no` | `403` | no |
| [`pipelex.org.not_found`](pipelex/org/not_found.md) | The organization's resource does not exist | `input` | `no` | `404` | no |
| [`pipelex.org.not_manageable`](pipelex/org/not_manageable.md) | The resource cannot be changed this way in its state | `input` | `no` | `409` | no |
| [`pipelex.org.already_exists`](pipelex/org/already_exists.md) | The organization's resource already exists | `input` | `no` | `409` | no |
| [`pipelex.org.promo_invalid`](pipelex/org/promo_invalid.md) | The promo code cannot be redeemed | `input` | `no` | `422` | no |
| [`pipelex.org.promo_credit_pending`](pipelex/org/promo_credit_pending.md) | The promo credit is pending | `runtime` | `no` | `502` | no |

## pipelex.catalog { #pipelex-catalog }

Saved methods in an organization's catalog.

| Code | Title | Domain | Retry | Status | `??` tolerates it |
|---|---|---|---|---|---|
| [`pipelex.catalog.not_found`](pipelex/catalog/not_found.md) | The saved method does not exist | `input` | `no` | `404` | no |
| [`pipelex.catalog.not_published`](pipelex/catalog/not_published.md) | The saved method has no published version | `input` | `no` | `409` | no |
| [`pipelex.catalog.being_deleted`](pipelex/catalog/being_deleted.md) | The saved method is being deleted | `input` | `no` | `409` | no |
| [`pipelex.catalog.deletion_failed`](pipelex/catalog/deletion_failed.md) | The saved method's deletion failed | `runtime` | `yes` | `503` | no |
| [`pipelex.catalog.update_conflict`](pipelex/catalog/update_conflict.md) | The saved method changed since it was read | `input` | `no` | `409` | no |
| [`pipelex.catalog.selector_invalid`](pipelex/catalog/selector_invalid.md) | The catalog selector is malformed | `input` | `no` | `422` | no |
| [`pipelex.catalog.link_conflict`](pipelex/catalog/link_conflict.md) | The directory is linked to another method | `input` | `no` | none (client) | not applicable |

## pipelex.run { #pipelex-run }

Pipelex's extensions to runs.

| Code | Title | Domain | Retry | Status | `??` tolerates it |
|---|---|---|---|---|---|
| [`pipelex.run.already_exists`](pipelex/run/already_exists.md) | A run with this id already exists | `input` | `no` | `409` | no |
| [`pipelex.run.graph_incomplete`](pipelex/run/graph_incomplete.md) | The run's graph left usage unattributed | `runtime` | `no` | `500` | no |

## pipelex.request { #pipelex-request }

Refusals of a request's shape that name a fact no core code carries.

| Code | Title | Domain | Retry | Status | `??` tolerates it |
|---|---|---|---|---|---|
| [`pipelex.request.dependency_key_mismatch`](pipelex/request/dependency_key_mismatch.md) | A dependency is keyed by another address than its manifest declares | `input` | `no` | `422` | no |

## pipelex.input { #pipelex-input }

Refusals of a run's input that name a fact no core code carries.

| Code | Title | Domain | Retry | Status | `??` tolerates it |
|---|---|---|---|---|---|
| [`pipelex.input.image_dimensions_unsupported`](pipelex/input/image_dimensions_unsupported.md) | An input image's dimensions are outside what the model reads | `input` | `no` | `422` | yes |
| [`pipelex.input.prompt_too_large`](pipelex/input/prompt_too_large.md) | A prompt's text and images together exceed what the model takes in one request | `input` | `no` | `422` | yes |

## pipelex.provider { #pipelex-provider }

Refusals of an inference provider that no core code describes.

| Code | Title | Domain | Retry | Status | `??` tolerates it |
|---|---|---|---|---|---|
| [`pipelex.provider.request_refused`](pipelex/provider/request_refused.md) | The provider refused the request | `runtime` | `no` | `502` | yes |

## pipelex.storage { #pipelex-storage }

Pipelex's storage addresses and uploads.

| Code | Title | Domain | Retry | Status | `??` tolerates it |
|---|---|---|---|---|---|
| [`pipelex.storage.uri_invalid`](pipelex/storage/uri_invalid.md) | The storage address is malformed | `input` | `no` | `422` | yes |
| [`pipelex.storage.not_found`](pipelex/storage/not_found.md) | A stored file is gone | `runtime` | `no` | `500` | no |
| [`pipelex.storage.object_missing`](pipelex/storage/object_missing.md) | No file is stored at this link | `input` | `no` | `404` | no |
| [`pipelex.storage.damaged`](pipelex/storage/damaged.md) | A stored file is damaged | `runtime` | `no` | `500` | no |
| [`pipelex.storage.unavailable`](pipelex/storage/unavailable.md) | Storage is unavailable | `runtime` | `yes` | `503` | yes |
| [`pipelex.storage.not_configured`](pipelex/storage/not_configured.md) | This deployment serves no storage for that address | `operator` | `no` | `500` | no |
| [`pipelex.storage.grant_unusable`](pipelex/storage/grant_unusable.md) | The upload grant is spent or expired | `runtime` | `yes` | `403` | no |
| [`pipelex.storage.grant_mismatch`](pipelex/storage/grant_mismatch.md) | The upload differs from its grant | `runtime` | `no` | `403` | no |
| [`pipelex.storage.upload_refused`](pipelex/storage/upload_refused.md) | Storage refused the upload | `runtime` | `no` | `403` | no |

## pipelex.security { #pipelex-security }

Pipelex's own refusals made for safety, each recorded as a security event.

| Code | Title | Domain | Retry | Status | `??` tolerates it |
|---|---|---|---|---|---|
| [`pipelex.security.reserved_key`](pipelex/security/reserved_key.md) | The request carries a reserved key | `input` | `no` | `422` | no |
| [`pipelex.security.result_outside_scope`](pipelex/security/result_outside_scope.md) | A result location lies outside the run | `runtime` | `no` | `500` | no |

## pipelex.config { #pipelex-config }

The runtime's own configuration.

| Code | Title | Domain | Retry | Status | `??` tolerates it |
|---|---|---|---|---|---|
| [`pipelex.config.invalid`](pipelex/config/invalid.md) | The runtime's configuration is invalid | `operator` | `no` | `500` | no |
| [`pipelex.config.syntax`](pipelex/config/syntax.md) | A configuration file does not parse | `operator` | `no` | `500` | no |
| [`pipelex.config.file_missing`](pipelex/config/file_missing.md) | A configuration file is missing | `operator` | `no` | `500` | no |
| [`pipelex.config.variable_missing`](pipelex/config/variable_missing.md) | A configuration variable is not set | `operator` | `no` | `500` | no |
| [`pipelex.config.credential_missing`](pipelex/config/credential_missing.md) | An inference backend has no credential | `operator` | `no` | `500` | no |
| [`pipelex.config.credential_refused`](pipelex/config/credential_refused.md) | A service refused the configured credential | `operator` | `no` | `500` | no |
| [`pipelex.config.dependency_missing`](pipelex/config/dependency_missing.md) | An optional dependency is not installed | `operator` | `no` | `500` | no |

## pipelex.plugin { #pipelex-plugin }

The plugins installed in the runtime.

| Code | Title | Domain | Retry | Status | `??` tolerates it |
|---|---|---|---|---|---|
| [`pipelex.plugin.not_found`](pipelex/plugin/not_found.md) | No plugin provides the configured choice | `operator` | `no` | `500` | no |
| [`pipelex.plugin.broken`](pipelex/plugin/broken.md) | A plugin failed to load | `operator` | `no` | `500` | no |
| [`pipelex.plugin.conflict`](pipelex/plugin/conflict.md) | Two plugins claim the same slot | `operator` | `no` | `500` | no |
| [`pipelex.plugin.api_mismatch`](pipelex/plugin/api_mismatch.md) | A plugin targets another plugin API | `operator` | `no` | `500` | no |

## pipelex.deployment { #pipelex-deployment }

The policies of a runner deployment.

| Code | Title | Domain | Retry | Status | `??` tolerates it |
|---|---|---|---|---|---|
| [`pipelex.deployment.orchestration_override_forbidden`](pipelex/deployment/orchestration_override_forbidden.md) | This deployment does not allow choosing the orchestration mode | `input` | `no` | `422` | no |
| [`pipelex.deployment.custom_code_requires_sandbox`](pipelex/deployment/custom_code_requires_sandbox.md) | Custom code needs a sandbox-hosted deployment | `operator` | `no` | `501` | no |
| [`pipelex.deployment.python_structures_refused`](pipelex/deployment/python_structures_refused.md) | Python structure classes are not allowed here | `method` | `no` | `422` | no |
| [`pipelex.deployment.declared_count_over_limit`](pipelex/deployment/declared_count_over_limit.md) | More items are asked for one slot than this runtime allows | `method` | `no` | `422` | no |
| [`pipelex.deployment.dry_run_mock_budget_exceeded`](pipelex/deployment/dry_run_mock_budget_exceeded.md) | A dry run of the method would build more mock items than this runtime allows | `method` | `no` | `422` | no |
| [`pipelex.deployment.dry_run_mock_text_budget_exceeded`](pipelex/deployment/dry_run_mock_text_budget_exceeded.md) | A dry run of the method would build more mock text than this runtime allows | `method` | `no` | `422` | no |
| [`pipelex.deployment.file_input_walk_budget_exceeded`](pipelex/deployment/file_input_walk_budget_exceeded.md) | Finding which steps read the run's file inputs would visit more pipes than this runtime allows | `method` | `no` | `422` | no |
| [`pipelex.deployment.image_paths_over_limit`](pipelex/deployment/image_paths_over_limit.md) | A structure a template reads holds more image fields than this runtime analyzes | `method` | `no` | `422` | no |
| [`pipelex.deployment.loop_turn_limit_exceeded`](pipelex/deployment/loop_turn_limit_exceeded.md) | A run went round a loop of the method more times than this runtime allows | `method` | `no` | `422` | no |
| [`pipelex.deployment.needed_inputs_walk_budget_exceeded`](pipelex/deployment/needed_inputs_walk_budget_exceeded.md) | Finding the inputs a method's pipes need would take more steps than this runtime allows | `method` | `no` | `422` | no |
| [`pipelex.deployment.pipe_run_budget_exceeded`](pipelex/deployment/pipe_run_budget_exceeded.md) | A run of the method would start more pipe runs than this runtime allows | `method` | `no` | `422` | no |
| [`pipelex.deployment.repeated_values_over_limit`](pipelex/deployment/repeated_values_over_limit.md) | A value of the run repeats its shared parts more than this runtime writes out | `method` | `no` | `422` | no |
| [`pipelex.deployment.validation_deadline_exceeded`](pipelex/deployment/validation_deadline_exceeded.md) | The dry runs of a validation of the method took longer than this runtime allows | `method` | `no` | `422` | no |
| [`pipelex.deployment.work_refused`](pipelex/deployment/work_refused.md) | This runtime's work policy refused the work | `method` | `no` | `422` | no |
| [`pipelex.deployment.work_out_of_memory`](pipelex/deployment/work_out_of_memory.md) | The runtime ran out of memory | `runtime` | `yes` | `503` | no |
| [`pipelex.deployment.token_claims_invalid`](pipelex/deployment/token_claims_invalid.md) | The token's claims cannot be used | `operator` | `no` | `500` | no |

## pipelex.docgen { #pipelex-docgen }

The document engines that print a PipeDocGen step's documents.

| Code | Title | Domain | Retry | Status | `??` tolerates it |
|---|---|---|---|---|---|
| [`pipelex.docgen.engine_unavailable`](pipelex/docgen/engine_unavailable.md) | No document engine prints this here | `operator` | `no` | `501` | no |
| [`pipelex.docgen.template_invalid`](pipelex/docgen/template_invalid.md) | The document template cannot be used | `method` | `no` | `422` | no |
| [`pipelex.docgen.resource_refused`](pipelex/docgen/resource_refused.md) | The document names a file it may not read | `method` | `no` | `422` | no |
| [`pipelex.docgen.content_unprintable`](pipelex/docgen/content_unprintable.md) | The document's content cannot be printed | `input` | `no` | `422` | yes |
| [`pipelex.docgen.print_timeout`](pipelex/docgen/print_timeout.md) | Printing the document took too long | `runtime` | `yes` | `504` | yes |
| [`pipelex.docgen.template_warning`](pipelex/docgen/template_warning.md) | The document template may be faulty | `method` | `no` | none (warning) | not applicable |
| [`pipelex.docgen.template_input_unfit`](pipelex/docgen/template_input_unfit.md) | The template a run supplied does not fit the step | `input` | `no` | `422` | yes |

## pipelex.validation { #pipelex-validation }

What a validation of a method covered, beyond its verdict.

| Code | Title | Domain | Retry | Status | `??` tolerates it |
|---|---|---|---|---|---|
| [`pipelex.validation.unused_pipe`](pipelex/validation/unused_pipe.md) | A pipe of the method is never run | `method` | `no` | none (warning) | not applicable |

## pipelex.sandbox { #pipelex-sandbox }

The Daytona sandbox that runs a method's own code.

| Code | Title | Domain | Retry | Status | `??` tolerates it |
|---|---|---|---|---|---|
| [`pipelex.sandbox.unavailable`](pipelex/sandbox/unavailable.md) | The Daytona sandbox could not be started | `runtime` | `yes` | `503` | yes |

## pipelex.codegen { #pipelex-codegen }

Code generated from a method.

| Code | Title | Domain | Retry | Status | `??` tolerates it |
|---|---|---|---|---|---|
| [`pipelex.codegen.output_conflict`](pipelex/codegen/output_conflict.md) | Codegen will not write there | `input` | `no` | `409` | no |
| [`pipelex.codegen.lock_invalid`](pipelex/codegen/lock_invalid.md) | The codegen lock is unreadable | `input` | `no` | `422` | no |
| [`pipelex.codegen.lock_unsupported`](pipelex/codegen/lock_unsupported.md) | The codegen lock needs a newer Pipelex | `operator` | `no` | `500` | no |
| [`pipelex.codegen.lock_not_found`](pipelex/codegen/lock_not_found.md) | No codegen lock in this directory | `input` | `no` | `404` | no |
| [`pipelex.codegen.drifted`](pipelex/codegen/drifted.md) | The generated code has drifted from its method | `input` | `no` | `409` | no |

## pipelex.connector { #pipelex-connector }

The toolsets a method's connectors offer a model.

| Code | Title | Domain | Retry | Status | `??` tolerates it |
|---|---|---|---|---|---|
| [`pipelex.connector.tool_not_in_toolset`](pipelex/connector/tool_not_in_toolset.md) | The tool is not in the connector's toolset | `method` | `no` | `422` | no |

## pipelex.erasure { #pipelex-erasure }

The erasure of runs and methods.

| Code | Title | Domain | Retry | Status | `??` tolerates it |
|---|---|---|---|---|---|
| [`pipelex.erasure.incomplete`](pipelex/erasure/incomplete.md) | The erasure left data behind | `runtime` | `yes` | `503` | no |

## pipelex.webhook { #pipelex-webhook }

The webhooks a caller registers to hear about its runs.

| Code | Title | Domain | Retry | Status | `??` tolerates it |
|---|---|---|---|---|---|
| [`pipelex.webhook.delivery_failed`](pipelex/webhook/delivery_failed.md) | A webhook was not delivered | `input` | `yes` | `502` | no |
| [`pipelex.webhook.secret_not_configured`](pipelex/webhook/secret_not_configured.md) | This runner has no secret to sign webhooks with | `input` | `no` | `422` | no |
