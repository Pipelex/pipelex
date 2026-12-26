---
title: "Telemetry & Observability"
description: "Production monitoring for Pipelex AI methods with Langfuse, OpenTelemetry, and PostHog integration. Track costs, latency, errors, and execution patterns."
---

# Telemetry & Observability

Production-ready monitoring for your AI methods.

## Overview

Pipelex provides comprehensive telemetry and observability capabilities to monitor your AI methods in production. Track costs, latency, errors, and execution patterns across multiple destinations. Every destination is yours, opt-in and configurable per integration mode (CLI, pytest, API), and none of it reports to Pipelex. The anonymous [usage statistics](../setup/usage-statistics.md) Pipelex collects are separate, with switches of their own.

## Langfuse Integration

Full observability of every inference call with complete span data. Every call opens a generation span, whether it is an LLM call, an image generation, an extraction, a search, a judgment, a transcription, a speech generation or a document print, with its model, its inputs and outputs, its tokens summed over every attempt, its cost at the model's declared rates, its latency and, when it fails, the category of its failure. Supports both Langfuse Cloud and self-hosted instances via the OTLP exporter. [Telemetry Setup](../setup/telemetry.md#what-an-inference-call-reports) lists what a generation span carries.

## OpenTelemetry (OTLP)

Send execution spans to any OTLP-compatible backend for integration with your existing observability stack. Configure multiple OTLP exporters with custom endpoints and headers to fan out telemetry to different destinations.

## PostHog Integration

Event tracking and AI span tracing with fine-grained privacy controls. Every inference call reaches PostHog as an `$ai_generation` naming its serving provider, its model id, its tokens, its cost and whether it failed. Choose between anonymous and identified modes. Configure what data to capture: content, pipe codes, output class names, and content length limits.

## Per-run attribution

A span or an event produced during a run is attributed to that run's own caller, not to the process that served it — which is what lets one deployment run many people's methods and still see each person's generations on their own timeline. The identity comes from the run: `user_id` is who started it, and the optional `extras` mapping carries your own opaque labels for it, such as which of your entities it belongs to, forwarded to PostHog as groups. Both are supplied where the run is, they ride the job through every nested pipe and across a process boundary, and they reach PostHog in the fields it reserves for identity — never as an event property or a span name. Work a host does for a known caller without it being a run is attributed the same way: validating a bundle, whose `pipe_dry_run` event and dry runs carry the caller the host passed, and an unhandled exception raised inside a run, which carries that run's caller out to the exception hook. Anything that names no caller of its own reports under the `user_id` you configured: an event outside any run and any caller's work, and a run on your own machine, whose caller is the literal `local` rather than a person a backend could tell apart — though its extras still ride as groups, because which entities a run belongs to is a separate question from who started it. See [Telemetry Setup](../setup/telemetry.md) for how to supply the extras.

## Privacy Controls

- **DO_NOT_TRACK** — Universal telemetry disable flag, respected by all integrations
- **Configurable destinations** — Turn PostHog, Langfuse and each OTLP exporter on or off independently
- **Content redaction, on PostHog only** — Control whether the spans sent to your PostHog include prompt and completion content, pipe codes and output class names. Langfuse and OTLP exporters always receive the full span data, prompts and completions included, so enable them only where that content may go
- **Mode-based gating** — Enable custom telemetry for CLI usage but disable it during unit tests

For configuration, see [Telemetry Configuration](../configuration/config-practical/telemetry-config.md) and [Telemetry Setup](../setup/telemetry.md).
