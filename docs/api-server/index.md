---
title: Pipelex API Server
description: "The Pipelex API server: the self-hostable FastAPI runner published as the pipelex/pipelex-api Docker image and the pipelex-api package, and the reference implementation of the MTHDS Protocol."
---

# Pipelex API Server

The Pipelex API server runs MTHDS methods over HTTP on infrastructure you host yourself. It is published as the [`pipelex/pipelex-api`](https://hub.docker.com/r/pipelex/pipelex-api) Docker image and as the `pipelex-api` package on PyPI, and its source is the [`api/` directory](https://github.com/Pipelex/pipelex/tree/main/api) of the pipelex repository.

!!! note "Released with pipelex, under pipelex's version"
    Every pipelex release also ships the server: the `pipelex-api` package pins the `pipelex` of the same version, and the image tag is that version too, so `pipelex/pipelex-api:X.Y.Z` runs pipelex X.Y.Z. The server was released on its own, from the `Pipelex/pipelex-api` repository, until v0.33.2; its image tag then jumped to the pipelex version that first shipped it. Its history up to then is the [server's changelog to v0.33.2](changelog.md), and its changes since are in the [Pipelex changelog](../changelog.md).

## The three-layer contract

This server is the source-available reference implementation of the **[MTHDS Protocol](https://mthds.ai)** — the minimal HTTP contract every MTHDS runner implements. The contracts nest:

```
MTHDS Protocol  ⊂  Pipelex API (this server)  ⊂  Pipelex hosted API
(the standard)     (protocol + extensions)       (+ durable runs, catalog, account)
```

- **MTHDS Protocol** — the routes `POST /execute`, `POST /start`, `POST /validate`, `GET /models`, `GET /version`, and the blob routes `POST /blobs/missing` and `PUT /blobs/{sha256}`, which the protocol makes optional and this server serves, declaring `blob_store: true` on `/version`. Tagged `x-mthds-protocol: true` in the [committed OpenAPI artifact](openapi/pipelex-api.openapi.yaml), and **only** those — the flag is how a conformance suite or a third-party runner extracts the portable subset.
- **Pipelex API (this server)** — the protocol verbatim, plus the Pipelex extensions: resolve and codegen (`/resolve`, `/codegen`), pipe I/O (`/pipe-io`), the model reference check (`/models/check`), editor tooling (`/lint`, `/format`), and the storage transport that reads back what a run stores (`/resolve-storage-url/bulk` and the signed download links it resolves to, `/storage/{key}`), which serves the hosted platform's bulk resolve contract for this server's own storage. `/upload` and the single `/resolve-storage-url` were removed, as [Storage Transport](storage-transport.md) explains.
- **Pipelex hosted API** (`api.pipelex.com/v1`) — everything here, same shapes, plus durable runs, the method catalog, and account management.

All routes are served under the `/v1` base path (clients compose `{base}/v1/{endpoint}`).

## What the API Offers

The API currently allows you to:

1. **Run** any Pipelex pipeline with flexible inputs (sync or async)
2. **Validate** any Pipelex pipeline to ensure correctness
3. **Resolve** a library closure into its normalized crate, and **codegen** typed artifacts from it (TypeScript/Zod, Pydantic, Pipelex structures)
4. **Describe** a method's inputs and output — its pipe I/O contracts, input form and output form, from which a client projects an inputs template
5. **Lint and format** single `.mthds` files for editor workflows
6. **List** available model presets and configurations, and **check** whether one model reference resolves, as what, to which model

## Deployment

Deploy the Pipelex API anywhere that runs Docker (your laptop, ECS, Cloud Run, Kubernetes, …) using our Docker image: [`pipelex/pipelex-api`](https://hub.docker.com/r/pipelex/pipelex-api).

### 1. Run with Docker

The only required env var is `OPENAI_API_KEY`. The image enables the `openai` backend, which serves every default language-model and image-generation tier of its model deck. To call another provider instead, such as Anthropic, Bedrock, Vertex or OpenRouter, mount your own backends override, as the [Configuration](configuration.md) page shows.

```bash
docker run --name pipelex-api -p 127.0.0.1:8081:8081 \
  -e OPENAI_API_KEY=your-openai-api-key \
  pipelex/pipelex-api:latest
```

This server asks for no credentials, so the command publishes its port to your own machine alone. Before you let other machines reach it, read [Authentication](#authentication). To require authentication on the API itself, add `-e AUTH_MODE=api_key -e API_KEY=your-secret` (or `AUTH_MODE=jwt` + `JWT_SECRET_KEY`). The full set of accepted env vars is documented in [Configuration](configuration.md) and in the server's [`.env.example`](https://github.com/Pipelex/pipelex/blob/main/api/.env.example).

If you'd rather keep config out of your shell history, use `--env-file .env` or a `docker-compose.yml` instead — see [Configuration → Setting env vars in Docker](configuration.md#setting-env-vars-in-docker) for both patterns.

To build the image yourself instead of pulling, replace `pipelex/pipelex-api:latest` with a local tag after `docker build -f api/Dockerfile -t pipelex-api .`, run from the root of a `Pipelex/pipelex` checkout: the build context is the repository root, so the image installs the pipelex library of the same commit.

### 2. Verify

```bash
curl http://localhost:8081/health
```

### 3. Run your first pipeline

Send a method and its inputs to `/v1/execute`. The method travels in `files`, a map from each file's path in the method's folder to that file's content; here the method is a single `.mthds` file:

```bash
curl -s http://localhost:8081/v1/execute \
  -H "Content-Type: application/json" \
  -d '{
    "files": {
      "summarize.mthds": "domain = \"hello\"\nmain_pipe = \"summarize\"\n\n[pipe.summarize]\ntype = \"PipeLLM\"\ndescription = \"Summarize the input text in one sentence\"\ninputs = { text = \"Text\" }\noutput = \"Text\"\nprompt = \"Summarize in one sentence:\\n@text\"\n"
    },
    "inputs": { "text": "Pipelex turns plain-language pipeline definitions into reproducible AI workflows that run as HTTP endpoints." }
  }'
```

The response contains `state: "COMPLETED"` and the result under `pipe_output.working_memory.root.<main_stuff_name>.content`. The run starts at the method's `main_pipe`, and `pipe_code` names another pipe of the method to start at.

`files` carries the whole method, not only its bundles: a `PipeDocGen` step's template, a `PipeFunc`'s Python module or a `METHODS.toml` travels beside the `.mthds` files, each at its path in the method's folder. A text file is sent as its text, a file that is not text as `{"base64": "..."}`, and, since this server keeps a blob store (`blob_store: true` on `GET /v1/version`), any file the server already holds can be sent as `{"sha256": "...", "size": n}`: `POST /v1/blobs/missing` names the files it lacks and where to upload each, so a method that has not changed is not uploaded again. See [Sending a method as a tree](pipe-run.md#sending-a-method-as-a-tree) and [Sending files by hash](pipe-run.md#sending-files-by-hash).

!!! note "`mthds_contents` is being retired"
    Earlier examples sent the method as `mthds_contents`, a JSON array of `.mthds` texts. The server still accepts it, with `bundle_b64` and `resources`, but a later release refuses all three, so send the method in `files`.

See **[Pipe Run →](pipe-run.md)** for every input shape (text, structured objects, `Document`, `Image`, …) and the full `/execute` and `/start` reference.

### 4. Customize the configuration

Need to change the execution mode, point to a different storage backend, or ship your own model deck? See **[Configuration →](configuration.md)** for how to provide your own `.pipelex/` config files to the Docker image. The base runs every pipeline in-process by default; distributed execution (Temporal, …) is added by a deployment flavor, not configured on the base.

## Base URL

Once deployed locally, the API is available at:

```
http://localhost:8081/v1
```

To run methods on it from the `pipelex` CLI, give its origin, without `/v1`, to `--base-url` or `PIPELEX_BASE_URL`: `http://localhost:8081`. A value with a path is refused before any request is sent. See [Running on the Hosted API](../tools/cli/run.md#running-on-the-hosted-api) for what such a server does and does not do for a CLI run.

## Authentication

The `AUTH_MODE` environment variable selects how the API authenticates its callers, with one of the modes below. An unset or empty `AUTH_MODE` means `none`. Any other value must spell a mode exactly as written here, lowercase included, or the server refuses to start with an error naming the valid modes: a mistyped mode never serves the API without the authentication it asked for.

Every mode decides from the request's headers alone, and every authenticated route authenticates a request before it reads the request's body: a request whose credential is missing or refused is answered with its `401` whatever its body holds. The one check that comes first is the server-wide size limit, `MAX_REQUEST_BODY_MIB`: a request declaring a larger body is answered with a `413` before it reaches any route.

### No Authentication (Default)

By default (`AUTH_MODE=none`), the API requires no authentication. This is the default for self-hosted deployments and for running behind an API Gateway that handles auth.

!!! warning "Trusted networks only"
    A server without authentication is for a network where you trust everyone who can reach it. Every caller can run methods at your expense and, since the server treats all of them as one tenant, read the files the server's own process can read and everything in its storage. Never expose such a server to the internet or to a shared network.

    On your own machine, publish the port to that machine alone, with `-p 127.0.0.1:8081:8081` as the quick start does. `-p 8081:8081` listens on every network interface. For anything else, choose one of the modes below. `AUTH_MODE=api_key` still makes all the holders of the key one tenant with the same reach, so give the key only to people you trust that far. `AUTH_MODE=jwt` gives each caller a scope of its own and reads no file of the server for them.

If you sit this API behind a trusted reverse proxy that authenticates users and forwards the caller identity via the `X-User-Id` header, set `TRUST_FORWARDED_IDENTITY_HEADERS=true` to honor it. The runner is a generic execution engine — it does not own user metadata (email, OAuth subject, auth method), so a single opaque caller id is the entire trusted surface. The value must be a single path-safe segment (`is_safe_user_id`), and one that is not is refused with a `422` `request.invalid` naming the header. **Default is off** — without this flag the API ignores `X-User-Id` entirely and the deployment is treated as single-tenant. With it on, a request arriving *without* the header is rejected with `401` `auth.missing_credential`, with no `WWW-Authenticate` challenge since the runner reads no bearer token in this mode: turning the flag on asserts that a proxy authenticates every caller, so a missing id means that proxy is absent, misconfigured or bypassed. Only enable it when your proxy strips any inbound copy of the header before adding its own; otherwise, any external client can spoof user identity by sending it directly.

Such a proxy owns the tenancy of what the runner stores, so it must also compute the scopes a request carries rather than forward the ones its caller sent. With this mode the runner takes both scopes as they arrive: `storage_scope` in the body of the run routes, `/v1/execute` and `/v1/start`, and `read_scope` in the body of the run routes, `/v1/validate`, `/v1/resolve`, `/v1/codegen` and `/v1/pipe-io`, and as the query parameter of `POST /v1/blobs/missing`. The proxy sets each of them to the scope of the tenant it authenticated, overwriting any value the caller sent, or removes it where the caller's own id is the right scope. A proxy that forwards them untouched lets a caller choose the storage it reads and writes. See [Host-supplied run context](pipe-run.md#host-supplied-run-context-storage_scope-and-analytics_groups) for what each scope bounds.

### API Key Authentication

Set `AUTH_MODE=api_key` and provide the `API_KEY` environment variable. Include it in the Authorization header:

```
Authorization: Bearer YOUR_API_KEY
```

```bash
docker run --name pipelex-api -p 8081:8081 \
  -e AUTH_MODE=api_key \
  -e API_KEY=your-api-key \
  pipelex/pipelex-api:latest
```

### JWT Authentication

Set `AUTH_MODE=jwt` and provide the `JWT_SECRET_KEY` environment variable:

```bash
docker run --name pipelex-api -p 8081:8081 \
  -e AUTH_MODE=jwt \
  -e JWT_SECRET_KEY=your-jwt-secret-key \
  pipelex/pipelex-api:latest
```

**JWT Requirements:**

- Tokens must be signed with the HS256 algorithm
- Tokens must contain a `user_id` claim that is a single path-safe segment (`is_safe_user_id`) — it becomes a key segment in storage paths, so provider-issued `sub` values carrying `/`, `#` or `:` (like `"google#abc"`) are NOT accepted. Deployments using OAuth must mint their own `user_id` claim mapping each caller to such a value.
- Pass the JWT in the Authorization header: `Authorization: Bearer YOUR_JWT_TOKEN`

## API Endpoints

Every failure is an RFC 9457 `application/problem+json` problem document — see **[Error Responses →](error-responses.md)**, and the [committed OpenAPI artifact](openapi/pipelex-api.openapi.yaml) for the statuses each route can produce.

### Health & Version

- `GET /` — Service identity banner (no auth required)
- `GET /health` — Health check (no auth required)
- `GET /v1/version` — MTHDS Protocol version handshake (no auth required): `{protocol_version, implementation, implementation_version, runtime_version, blob_store}`. Replaces the former `/pipelex_version` and `/api_version` routes.

### Pipe Run
Execute pipelines with flexible input formats, either synchronously or asynchronously.

- `POST /v1/execute` — Run a pipeline and wait for completion (200 + full result)
- `POST /v1/start` — Start a pipeline execution without waiting (202 + `StartAck`)
- `POST /v1/blobs/missing` — Which of a method's files, by hash, this runner lacks, each with a signed upload target
- `PUT /v1/blobs/{sha256}` — Upload one blob to its signed target (no bearer token: the signature authorizes it)

[Learn more →](pipe-run.md)

### Pipe Validate
Validate MTHDS content to ensure pipelines are correctly defined before execution.

- `POST /v1/validate` — Parse, validate, and dry-run pipelines

[Learn more →](pipe-validate.md)

### Pipe I/O
Read a method's I/O artifacts without a validation. A Pipelex API extension carrying the standard's artifacts.

- `POST /v1/pipe-io` — The pipe I/O contracts, input form and output form of one pipe, or of every pipe with `all_pipes`, beside the method's entry pipe and its pending signatures; no dry run. Takes the method as a tree in `files` or by `method_ref`, as `/v1/resolve` and `/v1/validate` do, and `include_files` echoes the method's `.mthds` bundles by tree path

[Learn more →](pipe-io.md)

### Resolve & Codegen
Resolve a library closure into its normalized crate, and project that crate into typed artifacts. Pipelex API extensions — not MTHDS Protocol routes, though the crate they emit is the standard's Library Crate Format.

- `POST /v1/resolve` — Resolve a closure into the normalized library crate (fully qualified refs, flattened refinement, materialized natives, fingerprint)
- `POST /v1/codegen` — Generate typed artifacts from the crate: `kind` (`types`) × `target` (`ts-zod`, `python-pydantic`, `python-structures`), plus the `codegen.lock` that makes the result reproducible offline

[Learn more →](codegen.md)

### MTHDS Tools
Lint and format single `.mthds` files without loading or executing a pipeline.

- `POST /v1/lint` — Return syntax, semantic, or schema diagnostics
- `POST /v1/format` — Return formatted content, changed status, and blocking syntax diagnostics

[Learn more →](mthds-tools.md)

### Models
List the models this runner can route to, and check one model reference against them.

- `GET /v1/models` — The protocol model deck this runner routes to (flat `models` list, plus category-keyed `aliases`/`waterfalls` routing extensions); optional single `?type=` category filter
- `GET /v1/models/check` — Whether one model reference (`?reference=`, optionally in one `?type=` category, `doc_gen` included) resolves on this runner, as what kind of reference and to which model, with suggestions when it does not; answered from pipelex's own parser and the deck lookups a validation runs (Pipelex API extension)

[Learn more →](models.md)

### Storage Transport
Read back what a run stores: a long text, a generated image or a received file travels in a run's answer as a `pipelex-storage://` reference, which a client resolves to a short-lived link and fetches. Pipelex API extensions serving the hosted platform's bulk resolve contract for this server's own storage, not mounted when the server trusts forwarded identity.

- `POST /v1/resolve-storage-url/bulk` — Resolve up to 100 references to signed download links, one verdict per reference in request order; a caller resolves what its runs may read, only under its own `user_id` under `AUTH_MODE=jwt`, and a refused reference is a value on its item, never a failed request
- `GET /v1/storage/{key}` — Download one stored object from its signed link (no bearer token: the signature authorizes it), under a validated bare media type that agrees with the type it was stored with

`POST /v1/upload` and the single `POST /v1/resolve-storage-url` are not served. To give a run a file, pass any public HTTP(S) URL (or base64 data URL) directly as `Document.content.url`.

[Learn more →](storage-transport.md)
