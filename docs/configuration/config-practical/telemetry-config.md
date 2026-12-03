---
description: "Set up custom telemetry destinations for observability data — send execution metrics to your own analytics and monitoring backends."
---

# Telemetry Configuration

## Overview

Telemetry configuration is stored in `.pipelex/telemetry.toml`. This file controls **your custom telemetry** destinations—where you want to send observability data for your own analytics and monitoring.

!!! info "One Telemetry Stream, Yours"
    The runtime has a single telemetry stream, and it is the one you configure in this file and send to your own backends. Nothing in this file reports to Pipelex. The anonymous usage statistics Pipelex collects are separate: this file neither configures nor reaches them, and [Usage Statistics](../../setup/usage-statistics.md) says how to turn them off.

    For an overview, see [Telemetry Setup](../../setup/telemetry.md).

## Configuration File Location

```
.pipelex/telemetry.toml
```

This file is created when you run `pipelex init telemetry` or `pipelex init`.

### Global vs project config

Telemetry config is layered: a project `.pipelex/telemetry.toml` is merged **on top of** the user's global `~/.pipelex/telemetry.toml`, not as a replacement. The load order is:

1. `~/.pipelex/telemetry.toml`
2. `~/.pipelex/telemetry_override.toml`
3. `{project_root}/.pipelex/telemetry.toml` *(if it exists and the project dir is distinct from the global dir)*
4. `{project_root}/.pipelex/telemetry_override.toml` *(same condition)*

Files are deep-merged, with later layers winning per leaf key. This means Langfuse keys or OTLP endpoints declared once in `~/.pipelex/telemetry.toml` keep applying across every project — a project file can override specific keys without redeclaring the rest.

!!! info "Project telemetry.toml is empty by default"
    To make the layering above actually work, `pipelex init` (when targeting a project's `.pipelex/`) drops in a **fully commented-out template**. Every section is present as documentation, but no key is set. This is deliberate: a value defined in the project file would otherwise override your global setting. Uncomment a key in the project template only when you want this project to diverge from your global telemetry config. Global init (`~/.pipelex/`) gets the active template with real defaults.

!!! note "List merge behavior"
    The `[[otlp]]` array and the `redact_properties` list do not concatenate across layers — the later layer replaces the whole list. If you want to add an OTLP exporter on top of the global set, redeclare all exporters in the layer that wins.

## Full Example Configuration

```toml
# Join the trace of the process that runs Pipelex (top-level, before any section)
join_host_trace = false

# Secret key of the stable pipe identifiers (top-level); no key, no pipe_id
# pipe_id_key = "${env:PIPELEX_PIPE_ID_KEY}"

# PostHog Configuration (Event tracking + AI span tracing)
[custom_posthog]
mode = "anonymous"                                   # "off" | "anonymous" | "identified"
# user_id = "your_user_id"                           # Required when mode = "identified"
endpoint = "${POSTHOG_ENDPOINT}"                     # Default: https://us.i.posthog.com
api_key = "${POSTHOG_API_KEY}"                       # Get from PostHog Project Settings
geoip = true                                         # Enable GeoIP lookup
debug = false                                        # Enable PostHog debug mode
redact_properties = [
    "prompt",
    "system_prompt", 
    "response",
    "file_path",
    "url",
]                                                    # Event properties to redact

# Event-style events to YOUR PostHog (pipeline_execute, pipe_run, the CLI's events...)
[custom_posthog.events]
enabled = true                                       # Send event-style events to your PostHog

# AI span tracing to YOUR PostHog
[custom_posthog.tracing]
enabled = true                                       # Send AI spans to your PostHog

# Privacy controls for data sent to YOUR PostHog only
[custom_posthog.tracing.capture]
content = false                                      # Capture prompt/completion content
content_max_length = 1000                            # Max length for captured content
pipe_codes = true                                    # Include pipe codes in span names
output_class_names = true                            # Include output class names in spans

# Portkey SDK Configuration
[custom_portkey]
force_debug_enabled = false                          # Force-enable Portkey SDK debug mode
force_tracing_enabled = false                        # Force-enable Portkey SDK tracing

# Langfuse Integration (receives FULL span data, no redaction)
[langfuse]
enabled = true
endpoint = "https://cloud.langfuse.com"              # Override for self-hosted Langfuse
public_key = "${LANGFUSE_PUBLIC_KEY}"
secret_key = "${LANGFUSE_SECRET_KEY}"

# Additional OTLP Exporters (array, receives FULL span data)
[[otlp]]
name = "my-collector"                                # Identifier for logging
endpoint = "https://otel.example.com/v1/traces"      # OTLP endpoint URL
headers = { Authorization = "Bearer ${OTLP_AUTH_TOKEN}" }
```

---

## Joining the host's trace

The top-level `join_host_trace` key decides whether Pipelex's spans join the OpenTelemetry trace of the process that runs it: a run continues the current span, follows its sampling decision, and its pipe and inference spans are made current while they run. [Telemetry Setup](../../setup/telemetry.md#joining-your-processs-trace) describes what it does and what it costs.

| Setting | Type | Default | Description |
|---------|------|---------|-------------|
| `join_host_trace` | boolean | `false` | Pipelex's spans join the host process's trace. Overridden by the `PIPELEX_JOIN_HOST_TRACE` environment variable (`true`, `false`, `1` or `0`; empty or blank counts as unset), itself overridden by `Pipelex.make(join_host_trace=...)`; a telemetry manager injected through `Pipelex.make(telemetry_manager=...)` states it for itself |

!!! warning "A span destination is required"
    With the switch on, the boot is refused with `pipelex.config.invalid` unless a destination of this file receives Pipelex's spans: an `[[otlp]]` exporter, `[langfuse]` enabled, or `[custom_posthog]` in `anonymous` or `identified` mode with `[custom_posthog.tracing]` enabled. Any one of them is enough, so `[custom_posthog]` may stay off. With `DO_NOT_TRACK` set, or in an integration mode `[telemetry_allowed_modes]` keeps off, Pipelex starts no span and the switch is inert.

---

## Stable pipe identifiers

The top-level `pipe_id_key` key turns on `pipe_id`, the identifier every pipe span carries that is stable across runs and is not the pipe code. [Telemetry Setup](../../setup/telemetry.md#stable-pipe-identifiers) describes what it is made from and how a run names its method.

| Setting | Type | Default | Description |
|---------|------|---------|-------------|
| `pipe_id_key` | string | (none) | The secret the identifiers are keyed with, at least 32 characters, shared by every process of a deployment. A placeholder whose variable is not set refuses the load, and a refused key is never quoted in the error. With no key, no span carries a `pipe_id` |

---

## PostHog Configuration

The `[custom_posthog]` section configures event tracking and optional AI span tracing to your own PostHog instance.

### `[custom_posthog]` Settings

| Setting | Type | Default | Description |
|---------|------|---------|-------------|
| `mode` | string | `"off"` | Telemetry mode: `"off"`, `"anonymous"`, or `"identified"` |
| `user_id` | string | (none) | Required when `mode = "identified"`. The identity for events that have no run — a run reports under its own caller |
| `endpoint` | string | `"https://us.i.posthog.com"` | PostHog endpoint URL |
| `api_key` | string | (required) | Your PostHog project API key |
| `geoip` | boolean | `true` | Enable GeoIP lookup for location data |
| `debug` | boolean | `false` | Log events locally without sending |
| `redact_properties` | array | `[]` | Event properties to redact before sending, `pipelex_version` among them |

#### Mode Options

- **`"off"`**: No events sent to your PostHog
- **`"anonymous"`**: Events sent without user identification. This covers your users too, and yourself: a run's own caller is never identified, its `extras` are never sent as groups, and a `user_id` left in the file is not sent either
- **`"identified"`**: Events and spans produced during a run are attributed to that run's caller, with its `extras` attached as groups. Your `user_id` is what everything else reports under — an event outside any run, and a run that names no distinguishable caller, which is every run on your own machine. The extras ride either way: a run may carry them without naming a caller

See [Telemetry Setup](../../setup/telemetry.md) for how a run supplies its caller and its groups.

#### Errors on your PostHog

While this stream is on, the errors Pipelex reports, a failed run, an uncaught exception and an API response answered as an operator's fault, reach it as `$exception` events through the built-in `posthog` error tracker. That tracker is selected in `pipelex.toml`, not here:

```toml
[runtime.error_tracking]
trackers = ["posthog"]   # remove "posthog" to keep errors off your PostHog
```

See [Error Tracker Plugins](../../under-the-hood/error-tracker-plugins.md) for the other trackers a plugin can add.

### `[custom_posthog.events]` Settings

Controls the event-style events sent to your PostHog instance: `pipeline_execute`, `pipeline_complete`, `pipe_run`, `pipe_complete`, `pipe_dry_run` and the CLI's events, such as `pipe_show`, `pipes_list`, `backends_show` and `graph_render`.

| Setting | Type | Default | Description |
|---------|------|---------|-------------|
| `enabled` | boolean | `true` | Send event-style events to your PostHog |

Switching them off leaves the AI spans and generations of `[custom_posthog.tracing]`, and the `$exception` events of the `posthog` error tracker, going to the same PostHog: it is meant for a host whose own events already record each run, so that a run is not counted twice. A file that omits the section keeps the events on. With `mode = "off"` nothing reaches your PostHog, whatever this switch says. [Telemetry Setup](../../setup/telemetry.md#your-posthog-stream-events-spans-and-errors) shows an example.

### `[custom_posthog.tracing]` Settings

Controls AI span tracing to your PostHog instance. It decides only whether your PostHog receives spans: `[[otlp]]` exporters and `[langfuse]` receive them whether it is on or off.

| Setting | Type | Default | Description |
|---------|------|---------|-------------|
| `enabled` | boolean | `false` | Send AI spans to your PostHog |

### `[custom_posthog.tracing.capture]` Settings

Privacy controls for what data is included in spans sent to **your** PostHog.

| Setting | Type | Default | Description |
|---------|------|---------|-------------|
| `content` | boolean | `false` | Capture prompt/completion content |
| `content_max_length` | integer | (unlimited) | Max length for captured content |
| `pipe_codes` | boolean | `false` | Include pipe codes in span names/attributes |
| `output_class_names` | boolean | `false` | Include output class names in spans |

A run may override `pipe_codes` and `output_class_names` together with its own `capture_pipe_codes`; see [Pipe codes for one run](../../setup/telemetry.md#pipe-codes-for-one-run).

!!! warning "Privacy Note"
    These capture settings only affect data sent to **your** PostHog. Langfuse and OTLP exporters always receive full span data without redaction.

The capture settings never redact what a generation names about its model and its usage: the serving provider, the model id and handle, the tokens, the cost, the attempt count and the failure's category always reach your PostHog, since none of them is content. A generation's span name keeps its output type, `Text`, `Image`, `Pages`, `Audio`, `Document`, or a judgment's or a transcription's `Object`, when the pipe code is redacted; only a structured output's class name is redacted with `output_class_names`. [Telemetry Setup](../../setup/telemetry.md#what-an-inference-call-reports) lists every property a generation carries.

---

## Portkey SDK Configuration

The `[custom_portkey]` section configures the Portkey SDK behavior when using the Portkey backend.

### `[custom_portkey]` Settings

| Setting | Type | Default | Description |
|---------|------|---------|-------------|
| `force_debug_enabled` | boolean | `false` | Force-enable Portkey SDK debug mode regardless of backend setting |
| `force_tracing_enabled` | boolean | `false` | Force-enable Portkey SDK tracing regardless of backend setting |

!!! info "When to Use"
    These settings are useful when you want to enable Portkey debugging or tracing globally without modifying individual backend configurations.

---

## Langfuse Configuration

The `[langfuse]` section enables integration with [Langfuse](https://langfuse.com/) for LLM observability. It works on its own: once enabled, Langfuse receives Pipelex's spans whatever `[custom_posthog]` says, `mode = "off"` included. A boot with Langfuse enabled and its keys missing is refused.

| Setting | Type | Default | Description |
|---------|------|---------|-------------|
| `enabled` | boolean | `false` | Enable Langfuse integration |
| `endpoint` | string | `"https://cloud.langfuse.com"` | Langfuse endpoint (override for self-hosted) |
| `public_key` | string | (required if enabled) | Langfuse public key |
| `secret_key` | string | (required if enabled) | Langfuse secret key |

!!! info "Full Data"
    Langfuse receives **full span data** including prompts, completions, and all metadata. There is no redaction applied.

---

## OTLP Exporters Configuration

The `[[otlp]]` section is an **array** that allows you to configure multiple OpenTelemetry Protocol exporters. Each exporter works on its own: it receives Pipelex's spans whatever `[custom_posthog]` says, `mode = "off"` included, so a backend of your own needs no PostHog stream.

| Setting | Type | Default | Description |
|---------|------|---------|-------------|
| `name` | string | (required) | Identifier for logging |
| `endpoint` | string | (required) | OTLP endpoint URL |
| `headers` | object | `{}` | HTTP headers for authentication |

### Example: Multiple OTLP Exporters

```toml
[[otlp]]
name = "datadog"
endpoint = "https://trace.agent.datadoghq.com/v1/traces"
headers = { "DD-API-KEY" = "${DD_API_KEY}" }

[[otlp]]
name = "honeycomb"
endpoint = "https://api.honeycomb.io/v1/traces"
headers = { "x-honeycomb-team" = "${HONEYCOMB_API_KEY}" }
```

### Example: an endpoint and an auth header from the environment

An exporter's `endpoint` and every header value resolve placeholders like any other string of this file, so a backend that keys its OTLP traces endpoint on a header, Sentry's `x-sentry-auth` for instance, needs nothing but configuration:

```toml
[[otlp]]
name = "sentry"
endpoint = "${env:SENTRY_OTLP_TRACES_ENDPOINT}"
headers = { "x-sentry-auth" = "${env:SENTRY_OTLP_AUTH}" }
```

!!! info "Full Data"
    OTLP exporters receive **full span data** including prompts, completions, and all metadata. There is no redaction applied.

---

## Environment Variable Substitution

All string values in `telemetry.toml` support environment variable substitution using the `${VAR_NAME}` syntax:

```toml
[custom_posthog]
endpoint = "${POSTHOG_ENDPOINT}"
api_key = "${POSTHOG_API_KEY}"

[langfuse]
public_key = "${LANGFUSE_PUBLIC_KEY}"
secret_key = "${LANGFUSE_SECRET_KEY}"

[[otlp]]
headers = { Authorization = "Bearer ${OTLP_AUTH_TOKEN}" }
```

This allows you to keep sensitive credentials in environment variables or `.env` files rather than committing them to version control.

### Variable Syntax Options

| Syntax | Description |
|--------|-------------|
| `${VAR_NAME}` | Use secrets provider (default: environment variable) |
| `${env:VAR_NAME}` | Force environment variable |
| `${secret:VAR_NAME}` | Force secrets provider |
| `${env:VAR\|secret:FALLBACK}` | Try env first, then secret as fallback |

---

## DO_NOT_TRACK Override

The `DO_NOT_TRACK` environment variable disables **all** telemetry globally:

```bash
# Linux/macOS
export DO_NOT_TRACK=1

# Windows PowerShell
$env:DO_NOT_TRACK = "1"

# Windows CMD
set DO_NOT_TRACK=1
```

When set, this disables:

- All custom telemetry (PostHog, Langfuse, OTLP)

---

## When telemetry.toml will not load

Pipelex tells you which of the two situations you are in, because the fix is different.

**Your file is out of date.** The settings are fine, the shape they are written in has moved on. Pipelex boots anyway — it carries the file forward in memory and warns you — and `pipelex doctor` reports the telemetry row as out of date. Make it permanent with:

```bash
pipelex migrate
```

That rewrites the file into the current shape and **keeps every setting that still has a home in it** — your PostHog key, your Langfuse credentials, your OTLP exporters. The few flat-format settings the current shape retired (`respect_dnt`, for one: `DO_NOT_TRACK` is now honoured unconditionally) are dropped, and the ledger entry names each of them and why. It backs the file up first. See [the migration ledger](../../migration-ledger.md) for what it does and does not touch.

**Your file is wrong.** A setting that is not a setting, a value outside what it accepts, or TOML that does not parse. The error names the fields; correct them in `telemetry.toml`. No command fixes this one, because nothing but you knows what you meant.

## Resetting Configuration

To start over — **discarding every setting in the file**, which is why it is not the answer to either situation above:

```bash
rm .pipelex/telemetry.toml
pipelex init telemetry
```

---

## Privacy and Compliance

- **Custom telemetry** gives you full control over what data is captured and where it's sent
- **PostHog tracing** includes granular privacy controls via the `capture` settings
- **Langfuse and OTLP** receive full data—configure these only if you're comfortable with that
- The `DO_NOT_TRACK` environment variable provides a global kill switch

For more information about our data practices, see our [Privacy Policy](https://go.pipelex.com/privacy-policy).

## Related Documentation

- [Telemetry Feature](../../features/telemetry.md) - Overview of telemetry capabilities
- [Telemetry Setup](../../setup/telemetry.md) - Step-by-step telemetry configuration guide
