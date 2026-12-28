---
title: "Configuration System"
description: "Multi-level TOML configuration for Pipelex: base defaults, project overrides, environment-specific, and run-mode-specific settings with environment variable support."
---

# Configuration System

Multi-level TOML configuration for full control over Pipelex behavior.

## Overview

Pipelex uses a layered TOML configuration system that lets you define sensible defaults and override them at any level: project, environment, or run mode. Each layer merges on top of the previous one, so you only need to specify what you want to change.

## Configuration Levels

1. **Package defaults** — Built into Pipelex (`pipelex.toml` in the package)
2. **Global tier** — `~/.pipelex/` for user-wide settings, or the directory the `PIPELEX_HOME` environment variable names (see [the home configuration directory](../configuration/index.md#the-home-configuration-directory-pipelex_home)): the base `pipelex.toml`, then its override sequence
3. **Project tier** — `{project_root}/.pipelex/` for project-specific settings, read once you [trust the folder](../configuration/project-trust.md): the base `pipelex.toml`, then the same override sequence

Within each tier, the base `pipelex.toml` is followed by an override sequence, merged in order (later wins per key):

- `pipelex_local.toml` — git-ignored, for machine-specific values
- `pipelex_{environment}.toml` — e.g. `pipelex_dev.toml`, `pipelex_prod.toml`. The environment is selected by the `PIPELEX_ENV` environment variable (accepted values: `local`, `dev`, `staging`, `prod`; defaults to `dev`).
- `pipelex_{run_mode}.toml` — e.g. `pipelex_normal.toml`, `pipelex_codex_cloud.toml`. The run mode is selected by the `RUN_MODE` environment variable (defaults to `normal`). Under a test run mode no run-mode file is read from a `.pipelex/` directory: the tests read `tests/pipelex_unit_test.toml` instead.
- `pipelex_override.toml` — general-purpose overrides
- `pipelex_temporary_override.toml` — last-resort, highest-precedence overrides within the tier

The entire global tier merges before the project tier, so any project-tier file — including the plain project `pipelex.toml` — overrides every global-tier file.

The two inference documents, `.pipelex/inference/backends.toml` and `.pipelex/inference/routing_profiles.toml`, have an override layer of their own: a `backends_override.toml` and a `routing_profiles_override.toml` beside them, git-ignored, each carrying only the keys it sets. The base file resolves as before (the project's copy if it has one, otherwise the global one) and the overrides merge over it, global tier first, then project tier — so one `~/.pipelex/inference/` override reaches every project on the machine, and deleting it restores the shipped default. See [Inference Backend Configuration](../configuration/config-technical/inference-backend-config.md#personal-overrides) for the files and the merge order.

## Environment Variables

Two configuration areas support `${...}` variable substitution in their TOML files: the inference backend configuration (`.pipelex/inference/backends.toml` and the per-backend TOML files under `.pipelex/inference/backends/`) and the telemetry configuration (`.pipelex/telemetry.toml`). In those files, use `${env:VAR}` for environment variables, `${secret:VAR}` for the secrets provider, and fallback chains like `${env:VAR|secret:VAR}`; a prefix other than `env` or `secret` is refused wherever it stands in a chain, even after a candidate that resolves. In the inference backend files, a variable stands only in a value a call sends, such as a key, an endpoint or a model id, never in a field that describes the model (see [Inference Backend Configuration](../configuration/config-technical/inference-backend-config.md)). The `pipelex.toml` layering described above performs no substitution of its own, so a `${env:VAR}` there stays a literal string, except in the credentials of the log sinks: the `otlp` sink's `headers` and the `gcp` sink's `credentials_file_path` accept the same placeholders, resolved when the sink is built (see [Logging Configuration](../configuration/config-practical/logging-config.md)).

## Key Configuration Areas

- **[Inference Backends](../configuration/config-technical/inference-backend-config.md)** — LLM providers, models, and routing
- **[Logging](../configuration/config-practical/logging-config.md)** — Log levels and output
- **[Telemetry](../configuration/config-practical/telemetry-config.md)** — Observability settings
- **[Reporting](../configuration/config-practical/reporting-config.md)** — Cost tracking and reports
- **[Dry Run](../configuration/config-pipeline-validation/dry-run-config.md)** — Mock generation settings

For full configuration reference, see [Configuration](../configuration/index.md).
