"""Shared request/response models for API routes.

These are API-server-only models. As of the MTHDS Protocol unification the
protocol itself defines no request model (the SDK runners take the basic args
as named parameters), so a server that wants a typed request body — like this
one — owns it. `RunRequest` / `StartRequest` are defined here, not imported.
"""

from __future__ import annotations

from typing import Annotated, Any, Self
from urllib.parse import urlparse

from mthds.protocol.pipe_output import VariableMultiplicity
from mthds.protocol.pipeline_inputs import PipelineInputs
from pipelex.core.pipes.declared_count_bounds import DECLARED_ITEM_COUNT_CEILING
from pipelex.core.pipes.declared_item_count import validate_requested_max_declared_item_count
from pipelex.core.pipes.pipe_output import PipeOutput
from pipelex.errors.security_target import SecurityTargetClass
from pipelex.methods.fetching import MethodProvenance
from pipelex.pipeline.pipeline_response import PipelexRunResultExecute, PipelexRunResultStart
from pipelex.pipeline.request_exceptions import PipelexRequestError
from pipelex.reporting.usage_records import TokensUsageRecord
from pipelex.system.job_metadata import PIPELINE_RUN_ID_MAX_LENGTH, PIPELINE_RUN_ID_PATTERN, validate_method_id, validate_pipeline_run_id
from pipelex.system.run_extras import validate_run_extras
from pipelex.system.storage_scope import validate_read_scope, validate_storage_scope
from pipelex.system.template_bindings import TemplateBinding, validate_template_bindings
from pipelex.tools.network.host_rules import classify_disallowed_host, is_disallowed_host
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic.functional_validators import SkipValidation

from pipelex_api.exceptions import CallbackUrlRefusedError, RequestFieldConflictError
from pipelex_api.limits import (
    DEFAULT_MAX_RESOURCE_FILE_KIB,
    DEFAULT_MAX_RESOURCES_PER_REQUEST,
    DEFAULT_MAX_RESOURCES_TOTAL_KIB,
    MAX_CALLBACK_URL_LEN,
    MAX_CALLBACK_URLS,
    MAX_METHOD_REF_LEN,
    MAX_MTHDS_FILE_BYTES,
    MAX_MTHDS_FILES_PER_REQUEST,
    MAX_PIPE_CODE_LEN,
)


def _ensure_mthds_file_within_bytes_limit(content: str) -> None:
    """Enforce the per-file size bound shared by every route that accepts inline MTHDS content."""
    if len(content.encode("utf-8")) > MAX_MTHDS_FILE_BYTES:
        msg = f"MTHDS file exceeds {MAX_MTHDS_FILE_BYTES // 1024} KiB limit"
        raise ValueError(msg)


def _bound_each_mthds_file(contents: list[str]) -> list[str]:
    for content in contents:
        _ensure_mthds_file_within_bytes_limit(content)
    return contents


InlineMthdsContents = Annotated[list[str], Field(max_length=MAX_MTHDS_FILES_PER_REQUEST), AfterValidator(_bound_each_mthds_file)]
"""A method's `.mthds` files sent inline, within the file-count and file-size limits of every route that takes them."""


class Base64FileEntry(BaseModel):
    """A file entry carrying the file's bytes in canonical padded standard Base64."""

    model_config = ConfigDict(extra="forbid")

    base64: str = Field(description="The file's bytes in canonical padded standard Base64.")


class HashFileEntry(BaseModel):
    """A file entry naming, by their SHA-256 and their size, bytes the receiver already holds in its blob store."""

    model_config = ConfigDict(extra="forbid")

    sha256: str = Field(pattern=r"^[0-9a-f]{64}$", description="The SHA-256 of the file's bytes, in lowercase hexadecimal.")
    size: int = Field(ge=0, description="The file's size in bytes, an integer written with no fraction or exponent.")


FileEntry = str | Base64FileEntry | HashFileEntry
"""One file of a method tree as it travels: its UTF-8 text, its bytes in Base64, or the hash of bytes the receiver holds."""

FILES_FIELD_DESCRIPTION = (
    "The method as a map of file entries, the MTHDS standard's form of a method tree that travels: each key is a tree "
    "path (relative, forward slashes, in Unicode NFC, no `.` or `..` segment, no segment starting with a dot), and each "
    'value is the file\'s UTF-8 text, `{"base64": ...}` holding its bytes, or `{"sha256": ..., "size": ...}` '
    "naming bytes this runner already holds (uploaded with `POST /v1/blobs/missing` then `PUT /v1/blobs/{sha256}`). The "
    "map is read from the request's JSON text: a key given twice, a key the membership rule keeps out of every tree "
    "(`.mthds/` included) and colliding keys are a 422 `method.package_invalid` whose `reason` is the refusal's code and "
    "whose `path` names the first path, a key leaving the tree is a 422 `security.input_path_refused`, a malformed entry "
    "is a 422 `request.invalid`, and hash entries the runner does not hold are one 422 `request.blobs_missing` whose "
    "`missing_blobs` parameter lists every such hash. Its `.mthds` files are the method's bundles and every other file is one a step may read, "
    "such as a `PipeDocGen` template or a `PipeFunc` module. With no `pipe_code`, the run starts at the method's entry pipe: "
    "the `main_pipe` of the `METHODS.toml` at the tree's root, in a domain exporting it, or, in a method with no manifest, "
    "the one `main_pipe` its bundles declare. Custom `.py` is only honored on a sandbox-hosted deployment."
)

DEPENDENCIES_FIELD_DESCRIPTION = (
    "PIPELEX-API EXTENSION (not part of the MTHDS Protocol) — the method packages the method calls by address that this "
    'runner cannot fetch, such as one an author has not published, as `{"<address>": <map of file entries>}`: each '
    "value is a tree of its own, read as `files` is, with a `METHODS.toml` at its root declaring the address it is keyed "
    "by. They are searched before the runner's installed copies, for this request alone. Accompanies `files`."
)

_RESOURCES_FIELD_FACTS = (
    "The files submitted with the bundle that its steps read, such as a PipeDocGen step's `template_file` (an "
    "`.xlsx`, `.docx`, `.pptx` or `.html` template): a JSON object mapping each file's bundle-relative path, exactly "
    "as the step names it, to the file's bytes in standard base64. A path must be relative and written with forward "
    "slashes, with no `..` segment, backslash or colon. Beside inline `mthds_contents`, every bundle of the request is "
    "read as sitting in one directory, and every file must be named by a step, or the request is refused with a 422 "
    "`BundleResourceNotNamedError`. Beside a method tree, `files` or `bundle_b64`, each file joins the tree at its path "
    "from the tree's root, where a file the tree already holds must have the same bytes. "
    f"By default at most {DEFAULT_MAX_RESOURCES_PER_REQUEST} files, {DEFAULT_MAX_RESOURCE_FILE_KIB} KiB each and "
    f"{DEFAULT_MAX_RESOURCES_TOTAL_KIB} KiB in all, decoded; a deployment sets its own with `MAX_RESOURCES_PER_REQUEST`, "
    "`MAX_RESOURCE_FILE_KIB` and `MAX_RESOURCES_TOTAL_KIB`. The files make one method tree with the bundles, which the run "
    "names by its digest: no file's bytes travel with the run, each being read where a step uses it."
)

RESOURCES_FIELD_DESCRIPTION = (
    f"{_RESOURCES_FIELD_FACTS} Being retired with `mthds_contents`, and refused by a later release: send these files in "
    "the method's tree, in `files`."
)
"""`resources` on the routes that also take `mthds_contents`, the run routes and `/validate`, with which it is retired."""

TREE_ROUTE_RESOURCES_FIELD_DESCRIPTION = (
    f"{_RESOURCES_FIELD_FACTS} Being retired, and refused by a later release: a file the steps read travels inside the "
    "method's tree, in `files`, at its path beside the bundle that names it."
)
"""`resources` on the routes that take a method only as `files` or `method_ref`: `/resolve`, `/codegen` and `/pipe-io`."""

MTHDS_CONTENTS_RETIRING_NOTE = "Being retired, and refused by a later release: send the method in `files`."
"""Opens the description of every request field that takes a method's bundles as `mthds_contents`."""


class RunRequest(BaseModel):
    """Body of `POST /execute` — this server's typed request model.

    The MTHDS Protocol has no request model (`mthds` deleted `RunRequest`: the
    request body is just the basic args the runner already takes as named
    parameters). pipelex-api keeps a typed model so it can publish the request
    schema in its OpenAPI artifact and parse the body once.

    The declared fields are the protocol's **basic** arguments. The model is
    deliberately open (`extra="allow"`): a caller may send extra request
    properties, and they are kept rather than silently dropped. Openness is not
    a waiver, though — an unknown key never satisfies the run-source
    precondition. Under the layered extension policy
    (`conformance/specs/pipelex-platform-api.md` → "Layered extension policy",
    in the `conformance` repo beside the tests that verify it), an
    extension-borne method selector is resolved by the layer that owns it
    BEFORE the request reaches this one, so a body arriving here with no source
    this server understands is an error whatever else it carries.

    Attributes:
        pipe_code: Code of the pipe to execute.
        mthds_contents: List of MTHDS bundle contents to load. Being retired, with `bundle_b64`
            and `resources`, in favor of `files`.
        inputs: Inputs in PipelineInputs format, as plain JSON — Pydantic validation is
            skipped to preserve the flexible format (strings, lists, objects); the runtime
            shapes each value against the entry pipe's declared input.
        output_name: Name of the output slot to write to.
        output_multiplicity: Output multiplicity setting.
        dynamic_output_concept_ref: Override for the dynamic output concept ref.
        bundle_b64: PIPELEX-API EXTENSION — base64-encoded zip of the method's folder, read
            as a map of its entries, so its names are judged by the method tree's rule as the
            keys of `files` are. The method packages it calls by address may travel with it
            under `.mthds/methods/<name>/`, each with its `METHODS.toml`, and are searched
            before the runner's installed copies. Mutually exclusive with `files`.
        files: The method as a map of file entries, the MTHDS standard's method tree: each
            value its text, its bytes in Base64, or the hash of bytes the runner holds. Read
            from the request's raw JSON text, never from this field, which only documents it.
        dependencies: PIPELEX-API EXTENSION — the method packages the method calls by address
            that the runner cannot fetch, each a map of file entries keyed by its address.
        method_ref: PIPELEX-API EXTENSION — run a published method by address instead of
            inline source. Resolved by THIS runner (git fetch at the tag, package located
            by manifest identity, its tree read from the commit's git objects); mutually
            exclusive with `mthds_contents` and with a method sent as a tree. `pipe_code`
            may accompany it to override the manifest's `main_pipe`.
        resources: The files the submitted bundle's steps read, such as a PipeDocGen
            step's `template_file`, as `{bundle_relative_path: base64}`. Accompanies inline
            `mthds_contents` or a method sent as a tree, which they join, never a `method_ref`.
    """

    model_config = ConfigDict(extra="allow")

    pipe_code: str | None = None
    mthds_contents: InlineMthdsContents | None = Field(
        default=None,
        description=(
            f"{MTHDS_CONTENTS_RETIRING_NOTE} The method's `.mthds` files as raw strings, always an array, even for a single "
            "file; with no `pipe_code`, a file must declare `main_pipe`. Mutually exclusive with `files`, `bundle_b64` and "
            "`method_ref`."
        ),
    )
    inputs: Annotated[PipelineInputs | None, SkipValidation] = None
    output_name: str | None = None
    output_multiplicity: VariableMultiplicity | None = None
    dynamic_output_concept_ref: str | None = None
    bundle_b64: str | None = Field(
        default=None,
        description=(
            "PIPELEX-API EXTENSION (not part of the MTHDS Protocol) — base64-encoded zip of the method's folder, read as a "
            "map of its entries, so the archive's names are judged by the method tree's rule as the keys of `files` are. "
            "The method packages it calls by address may travel with it under `.mthds/methods/<name>/`, each with its "
            "`METHODS.toml`; they are searched before the runner's installed copies, for this run alone. "
            "Mutually exclusive with `files`. Custom `.py` is only honored on a sandbox-hosted deployment. Being retired "
            "with `mthds_contents`, and refused by a later release: send the method in `files`."
        ),
    )
    # Documents the wire only: the map is read from the request's raw JSON text (`pipelex_api.method_tree_request`),
    # since a key given twice or a size written `13.0` is visible there alone, so the value is never validated here.
    files: Annotated[dict[str, FileEntry] | None, SkipValidation] = Field(default=None, description=FILES_FIELD_DESCRIPTION)
    dependencies: Annotated[dict[str, dict[str, FileEntry]] | None, SkipValidation] = Field(default=None, description=DEPENDENCIES_FIELD_DESCRIPTION)
    method_ref: str | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_METHOD_REF_LEN,
        description=(
            "PIPELEX-API EXTENSION (not part of the MTHDS Protocol) — run a published method by reference instead of "
            "inline source. Address form: `github.com/<owner>/<repo>[/<selector>][@<tag>]` (e.g. "
            "`github.com/Pipelex/methods/documents@v0.1.0`) — resolved by THIS runner: the repository is fetched at the "
            "tag (a bare address means the default branch at HEAD), the package is located by manifest identity, and "
            "the resolved commit SHA is recorded as `method_provenance` on the response. Mutually exclusive with "
            "`mthds_contents` and with a method bundle (`bundle_b64` / `files`); `pipe_code` may accompany it to "
            "override the manifest's `main_pipe`. A package shipping custom Python is only honored on a sandbox-hosted "
            "deployment, and a package declaring Python structure classes is always refused — hosted execution accepts "
            "MTHDS concepts and sandboxed PipeFuncs, not in-process Python."
        ),
    )
    resources: dict[str, str] | None = Field(default=None, description=RESOURCES_FIELD_DESCRIPTION)

    @model_validator(mode="before")
    @classmethod
    def validate_request(cls, values: dict[str, Any]) -> dict[str, Any]:
        # Each refusal here raises `PipelexRequestError`, which pydantic does not wrap, since it is no `ValueError`:
        # it reaches the route as itself, a `PipelexError` carrying `request.invalid`, and the global handler
        # answers it with that code, as the protocol's `PipelineRequestError` it also is.
        # The protocol requires at least one of pipe_code / mthds_contents. A method bundle
        # (`bundle_b64` / `files`) carries its own `.mthds` — so it satisfies the precondition
        # on its own (the run then starts at the method's entry pipe). Extension args carry
        # NO waiver: see the class docstring and `_refuse_source_less_extension_body`, which
        # authors the better message for that case where the raw body is still in hand.
        has_bundle = values.get("bundle_b64") is not None or values.get("files") is not None
        has_method_ref = values.get("method_ref") is not None
        # A bundle carries its own `.mthds`; combining it with inline `mthds_contents` would load
        # both into one library with no dedup, so a shared domain collides deep in the run with an
        # opaque duplicate-domain error. Refuse the combination up front (a bundle + `pipe_code` — to
        # pick which pipe in the bundle to run — is still fine).
        if has_bundle and values.get("mthds_contents"):
            msg = "A method bundle (bundle_b64 / files) and inline mthds_contents are mutually exclusive; send one or the other."
            raise PipelexRequestError(msg, field="mthds_contents")
        # `method_ref` is a complete run source of its own (the fetched package carries its
        # `.mthds` and its entry pipe): exactly one source per request, so it excludes both
        # inline contents and a bundle. `pipe_code` beside it is fine — it overrides the
        # manifest's `main_pipe` to pick which pipe in the fetched package to run.
        if has_method_ref and values.get("mthds_contents"):
            msg = "method_ref and inline mthds_contents are mutually exclusive; send one or the other."
            raise PipelexRequestError(msg, field="method_ref")
        if has_method_ref and has_bundle:
            msg = "method_ref and a method bundle (bundle_b64 / files) are mutually exclusive; send one or the other."
            raise PipelexRequestError(msg, field="method_ref")
        # `resources` are the files the submitted bundle's steps read, so they accompany a bundle the request
        # carries: inline contents or a method bundle. A fetched package's files are its own.
        if values.get("resources"):
            if has_method_ref:
                msg = "resources accompany inline mthds_contents or a method bundle; a method_ref's files are the package's own."
                raise PipelexRequestError(msg, field="resources")
            if not values.get("mthds_contents") and not values.get("mthds_content") and not has_bundle:
                msg = "resources accompany the bundle whose steps read them: send them with mthds_contents or a method bundle."
                raise PipelexRequestError(msg, field="resources")
        # `dependencies` are the packages the method sent in `files` calls, so they accompany that tree.
        if values.get("dependencies") is not None and values.get("files") is None:
            msg = "dependencies accompany the method's own files: send the method's tree in files, and its dependencies beside it."
            raise PipelexRequestError(msg, field="dependencies")
        if values.get("pipe_code") is None and not values.get("mthds_contents") and not has_bundle and not has_method_ref:
            msg = (
                "pipe_code and mthds_contents cannot both be empty. Either: both are provided, or if there are no mthds_contents, "
                "then pipe_code must be provided and must reference a pipe already registered in the library. "
                "If mthds_contents is provided but no pipe_code, one of the contents must declare a main_pipe."
            )
            raise PipelexRequestError(msg, field="pipe_code")
        return values

    @classmethod
    def _refuse_source_less_extension_body(cls, *, request_body: dict[str, Any], mthds_contents: list[str] | None) -> None:
        """Diagnose "a hosted client was pointed at this runner" before the generic precondition fires.

        This lives here, and not in `validate_request`, because only the RAW body still
        holds the keys the message needs to name: the model copies the declared fields
        only, so by the time the validator runs the unknown keys are already gone.

        Fires only when the body carries NO run source this server understands AND at
        least one key it does not handle. A source-less body whose every key IS handled
        falls through to `validate_request`'s base guidance — there is no extension to
        name there. Wording stays deployment-neutral: the runner does not know whether
        it is hosted, so it reports what it handles, never what the caller "should have"
        deployed.

        Precedence: `_parse_request` validates `PipelineApiExtras` before calling
        `from_body`, so a body that is BOTH source-less and carries a malformed handled
        extra (a non-http(s) `callback_urls` entry, say) gets the extras 422 and never
        reaches this diagnostic. That ordering is deliberate — both are caller mistakes
        answered with the same status and error domain, and demoting a concrete malformed
        value to surface a second message would be the worse trade. The naming guarantee
        therefore covers the single-fault case.
        """
        has_bundle = request_body.get("bundle_b64") is not None or request_body.get("files") is not None
        if request_body.get("pipe_code") is not None or mthds_contents or has_bundle or request_body.get("method_ref") is not None:
            return
        # `PipelineApiStartExtras` is defined below in this module — resolved at call time, which is
        # always after import. Its fields are the API-server-only keys the routes DO handle —
        # `_validate_extras` validates the body against it, or against `PipelineApiExtras`, whose fields
        # it extends — so naming one of them as "not handled" would be a lie.
        handled_keys = set(cls.model_fields) | set(PipelineApiStartExtras.model_fields) | {"mthds_content"}
        unhandled_keys = sorted(key for key in request_body if key not in handled_keys)
        if not unhandled_keys:
            return
        named = ", ".join(f"`{key}`" for key in unhandled_keys)
        msg = (
            "This request carries no run source this server understands (pipe_code, mthds_contents, "
            f"or a method bundle). The extension args it does carry ({named}) are not handled by this "
            "deployment — a hosted-only selector such as `method_id` must be sent to the hosted API, "
            "which resolves it into a run source before any runner sees the request."
        )
        raise PipelexRequestError(msg, field=unhandled_keys[0], unsupported_reason="hosted_only_extension")

    @classmethod
    def from_body(cls, request_body: dict[str, Any]) -> RunRequest:
        """Build a RunRequest from the raw request-body dictionary.

        Supports both the singular `mthds_content` (legacy) and plural
        `mthds_contents`. `inputs` defaults to `{}` so a body that omits it
        still parses.
        """
        mthds_contents = request_body.get("mthds_contents")
        if mthds_contents is None:
            mthds_content = request_body.get("mthds_content")
            if mthds_content is not None:
                mthds_contents = [mthds_content]
        cls._refuse_source_less_extension_body(request_body=request_body, mthds_contents=mthds_contents)
        return cls(
            pipe_code=request_body.get("pipe_code"),
            mthds_contents=mthds_contents,
            inputs=request_body.get("inputs", {}),
            output_name=request_body.get("output_name"),
            output_multiplicity=request_body.get("output_multiplicity"),
            dynamic_output_concept_ref=request_body.get("dynamic_output_concept_ref"),
            bundle_b64=request_body.get("bundle_b64"),
            files=request_body.get("files"),
            dependencies=request_body.get("dependencies"),
            method_ref=request_body.get("method_ref"),
            resources=request_body.get("resources"),
        )


# The one rule of a run id (`pipelex.system.job_metadata.validate_pipeline_run_id`), as the published schema states
# it, derived from the runtime's own pattern so the two cannot drift. `StartRequest` enforces it as well, and
# `PipelineApiExtras` validates the wire on both routes with the runtime's own function, which also refuses the
# reserved values a JSON Schema pattern cannot exclude.
_PIPELINE_RUN_ID_SCHEMA_PATTERN = f"^{PIPELINE_RUN_ID_PATTERN.pattern}$"
_PIPELINE_RUN_ID_RULE = (
    "One to 128 ASCII letters, digits, `_` or `-`, and neither `untitled` nor `dry_run_untitled`, which are reserved; "
    "any other value is refused with a 422 `request.invalid` naming the field, before the run is registered."
)
_START_PIPELINE_RUN_ID_DESCRIPTION = (
    "The run's id, chosen by the caller: the start ack echoes it, the run and its webhooks' events carry it as sent, "
    "and a run of the same caller still in flight under the same id refuses this one with a 409 "
    "`pipelex.run.already_exists`; another caller's run under the same id is no conflict. Omit it and the "
    f"runner generates one. {_PIPELINE_RUN_ID_RULE}"
)


class StartRequest(RunRequest):
    """Body of `POST /start` — `RunRequest` plus the optional `pipeline_run_id`.

    `pipeline_run_id` is the client-supplied run identifier; this source-available
    runner accepts it (the server-generated id echoed in the start ack is always
    authoritative). Extension args pass through `extra="allow"` exactly as on
    `RunRequest`.
    """

    pipeline_run_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=PIPELINE_RUN_ID_MAX_LENGTH,
        pattern=_PIPELINE_RUN_ID_SCHEMA_PATTERN,
        description=_START_PIPELINE_RUN_ID_DESCRIPTION,
    )


_CALLBACK_URLS_DESCRIPTION = (
    "PIPELEX-API EXTENSION (not part of the MTHDS Protocol) — the caller's webhooks. When the run ends, the runner "
    "POSTs the run.finished event to each URL, signed in the Standard Webhooks format under the secret its operator "
    "configures (webhook-id, webhook-timestamp and webhook-signature headers): `type`, `timestamp` (when the run "
    "ended), `attempt`, and `data`, the run as the protocol's status read serves it (`pipeline_run_id`, `status` "
    "`completed` or `failed`, and a failed run's `error`, a problem without `status`). It does not carry the run's "
    "output. Each URL is delivered on its own, with a short retry and no redirect followed, and its failure never "
    "changes the run. A runner whose operator configured no signing secret refuses a request carrying any with a 422 "
    "`pipelex.webhook.secret_not_configured`. http/https only; private, loopback, link-local and cloud-metadata hosts "
    "are rejected."
)

_EXECUTE_PIPELINE_RUN_ID_DESCRIPTION = (
    "PIPELEX-API EXTENSION (not part of the MTHDS Protocol on `/execute`) — the run's id, chosen by the caller, as "
    "`/start` takes it: the run and its webhooks' events carry it as sent, and a run of the same caller still in flight "
    "under the same id refuses this one with a 409 `pipelex.run.already_exists`; another caller's run under the same id "
    f"is no conflict. Omit it and the runner generates one. {_PIPELINE_RUN_ID_RULE}"
)

_STORAGE_SCOPE_DESCRIPTION = (
    "PIPELEX-API EXTENSION (not part of the MTHDS Protocol) — the host-supplied prefix every object "
    "this run writes lands under. One to four path-safe segments (e.g. `tenant/run` or "
    "`org/workspace/method/run`); the runtime composes its own leaves (`assets/`, `generated/`, `results/`, "
    "`payloads/`) onto "
    "it and never interprets the value. Omit it and the run is scoped to the caller's own id, which "
    "is correct for a single-tenant deployment and wrong for a multi-tenant one — a host serving many "
    "tenants MUST send this."
)

_READ_SCOPE_DESCRIPTION = (
    "PIPELEX-API EXTENSION (not part of the MTHDS Protocol) — the host-supplied prefix every stored object "
    "this run reads must lie under, and on a scoped run no local path is read at all. One to three "
    "path-safe segments, which must be the `storage_scope` or one of its leading segments, since a run "
    "reads back what it writes. Omit it and the run is scoped to the caller's own id when the deployment "
    "identifies callers, and unscoped when it is single-tenant — a host serving many tenants MUST send this."
)

_ANALYTICS_GROUPS_DESCRIPTION = (
    "PIPELEX-API EXTENSION (not part of the MTHDS Protocol) — the host-supplied groups this run's "
    'telemetry belongs to, as a mapping of group type to group key (e.g. `{"organization": "org_acme"}`). '
    "The runtime never reads a key by name: it carries the mapping on the run as its `extras` and stamps it on every span as "
    "`pipelex.run.extras`, so every OpenTelemetry exporter receives it, and the deployment's own "
    "PostHog stream, in `identified` mode, forwards it as the capture's groups. "
    "Group types are lowercase snake_case starting with a letter, at most 32 characters; group keys "
    "are 1 to 128 characters from `[A-Za-z0-9_-]`; at most five entries. Omit it and the run belongs to no "
    "group, which is right for a single-tenant deployment."
)

# The host's opaque key of the stored method a run belongs to. The runtime keeps it as the run's method id
# (`RunMetadata.method_id`), but the wire field is named apart from the hosted catalog selector on purpose: this
# server never resolves a stored method, and the layered extension policy keeps that selector's name out of the
# contract it publishes, so the host sends its own id under this neutral key, beside the run's source.
_METHOD_KEY_DESCRIPTION = (
    "PIPELEX-API EXTENSION (not part of the MTHDS Protocol) — the host's own opaque key of the stored method this run "
    "belongs to, sent beside the run's source. This server never resolves it into a method: the runtime carries it on the "
    "run, stamps it on every span as the run's method, and uses it as the method's identity behind each pipe's stable "
    "identifier `pipelex.pipe.id`. 1 to 128 characters from `[A-Za-z0-9_-]`, else a 422. Omit it for a run that belongs "
    "to no stored method."
)

_TEMPLATE_BINDINGS_DESCRIPTION = (
    "PIPELEX-API EXTENSION (not part of the MTHDS Protocol) — host-computed: the office templates the host binds, for this "
    "run, to the template roles its `PipeDocGen` steps name with `template_role`, each as `{role_key, format, sha256}`: the "
    "role (such as `letterhead`, matched against a step's role by their fold, Unicode NFKC, then case folded, then "
    "trimmed), the file's format (`docx`, `xlsx` or `pptx`), and the SHA-256 of its bytes, 64 lowercase hexadecimal "
    "digits. The runner reads each file through its method file store by that hash, under the run's `read_scope`, so the "
    "host puts the file among the scope's blobs first: a hash the scope's blobs do not hold is a 422 `request.blobs_missing` "
    "listing it. Before any step starts, each bound file is checked against every "
    "step naming its role with the step's engine's template checker, and must read every field the step's own "
    "`template_file` reads, or every input of a step with none: a step prints on a file that fits, and on its own "
    "`template_file` or its auto-layout otherwise, with a warning, never failing the run. At most one file per role and "
    "format, and at most 64 bindings; any other value is a 422 `request.invalid` naming this field. Omit it and every step "
    "naming a role prints on its fallback."
)

_CAPTURE_PIPE_CODES_DESCRIPTION = (
    "PIPELEX-API EXTENSION (not part of the MTHDS Protocol) — whether this run's telemetry may carry its pipe codes and "
    "output class names, overriding the deployment's `custom_posthog.tracing.capture.pipe_codes` for this run alone: "
    "`true` sends the real values, `false` the redaction marker. It travels with the run to every process that runs a "
    "part of it. Omit it to keep the deployment's setting."
)

_MAX_LOOP_TURNS_DESCRIPTION = (
    "PIPELEX-API EXTENSION (not part of the MTHDS Protocol) — host-computed: the most turns this run may take round one "
    "loop of its method, a pipe started again while it is still running below itself, such as a sequence whose condition "
    "runs it again. The turn past it fails the run with `pipelex.deployment.loop_turn_limit_exceeded`, naming the loop. It "
    "replaces the deployment's `[interpreter.pipe_run] max_loop_turns` for this run, such as a multi-tenant host sending "
    "the limit of the caller's plan; the deployment's `pipe_stack_limit` still bounds how deeply pipe runs nest. It must be "
    "a JSON integer of at least 1. It travels with the run to every process that runs a part of it. Omit it to keep the "
    "deployment's limit."
)

_VALIDATED_RUNTIME_VERSION_DESCRIPTION = (
    "PIPELEX-API EXTENSION (not part of the MTHDS Protocol), read by `/start` alone — the Pipelex runtime version whose "
    "validation passed this run's method, as the host's validation stamp for the method's tree records it. `/start` "
    "loads no method: the worker running the run loads it, and a worker running this version does not validate it "
    "again, its only load being the one the run needs. Omit it, or send another version, and the worker validates the "
    "method (load and dry run) before it runs, failing the run with the invalid verdict when it is invalid."
)

# A version as a package index writes one: letters, digits, dots, `+`, `-` and `_`.
_VALIDATED_RUNTIME_VERSION_PATTERN = r"^[0-9A-Za-z.+_-]+$"
_VALIDATED_RUNTIME_VERSION_MAX_LENGTH = 64

MAX_DECLARED_ITEM_COUNT_DESCRIPTION = (
    "PIPELEX-API EXTENSION (not part of the MTHDS Protocol) — raises, for this request alone, the most items the method "
    "may declare for one slot, an input or an output written `Concept[N]` or a controller step's `nb_output`, and the "
    "most a run may ask for with `output_multiplicity`. The maximum in force is the larger of this value and the "
    "deployment's `[interpreter.method_limits] max_declared_item_count`, so a value below the deployment's lowers "
    "nothing. A validation's dry run builds one mock item per declared item, so the method loads under that maximum: one "
    "declaring more is refused with `pipelex.deployment.declared_count_over_limit`, as an invalid verdict on `/validate` "
    "and a 422 on a run. It must be a JSON integer, never a boolean or a string, from 1 to the deployment's "
    "`[interpreter.method_limits] max_declared_item_count_ceiling`, which is the deployment's own maximum unless the "
    "deployment sits behind a trusted front that sets it, such as a multi-tenant host sending the maximum of the "
    "caller's plan; any other value is a 422 `request.invalid` naming this field. It travels with a run to every process "
    "that runs a part of it. Omit it to keep the deployment's maximum."
)


def _within_the_deployments_ceiling(value: int | None) -> int | None:  # kw-only: ignore
    """Refuse a request's maximum past the deployment's ceiling: the field is public JSON, so a caller could raise its own limit."""
    if value is None:
        return None
    return validate_requested_max_declared_item_count(value=value)


# The type every route loading a method gives its `max_declared_item_count`: a strict integer, never `true` read as 1 nor
# `"5"` read as 5, held to the deployment's ceiling once it parses. `RunParameterError` is a `ValueError`, so pydantic
# turns the ceiling's refusal into a validation error naming the field, which the server answers with a 422.
RequestMaxDeclaredItemCount = Annotated[int | None, AfterValidator(_within_the_deployments_ceiling)]


def max_declared_item_count_field() -> Any:
    """The optional `max_declared_item_count` field every route loading a method takes, with its one description and bounds.

    Strict, so a JSON boolean or string is refused rather than coerced; the deployment's ceiling is the
    `RequestMaxDeclaredItemCount` type's check.
    """
    return Field(default=None, strict=True, ge=1, le=DECLARED_ITEM_COUNT_CEILING, description=MAX_DECLARED_ITEM_COUNT_DESCRIPTION)


_CALLER_ANALYTICS_GROUPS_DESCRIPTION = (
    "PIPELEX-API EXTENSION (not part of the MTHDS Protocol) — the host-supplied groups the caller of this request "
    'belongs to, as a mapping of group type to group key (e.g. `{"organization": "org_acme"}`), exactly as a run '
    "request states them. The work this request does is not a run, but it still emits telemetry — the validation "
    "sweep's `pipe_dry_run` event and its dry runs — and that telemetry is attributed to the caller: the "
    "authenticated user and these groups. Same rules and same 422 `InvalidAnalyticsGroups` refusal as on "
    "`/execute` and `/start`. Omit it and the caller belongs to no group."
)


class CallerAnalyticsGroupsMixin(BaseModel):
    """The optional `analytics_groups` of a request whose work is done for a caller without being a run.

    `/validate` dry-runs the submitted pipes, and the runtime attributes that
    telemetry to the caller it is handed (`pipelex.system.caller_identity.CallerIdentity`). The user
    comes from the trusted auth layer, as on a run; the groups come from the body, as on a run, and are
    refused at the wire with the runtime's own rules.
    """

    analytics_groups: dict[str, str] | None = Field(default=None, description=_CALLER_ANALYTICS_GROUPS_DESCRIPTION)

    @field_validator("analytics_groups")
    @classmethod
    def _validate_caller_analytics_groups(cls, value: dict[str, str] | None) -> dict[str, str] | None:
        if value is None:
            return None
        return validate_run_extras(value=value)


_ORCHESTRATION_MODE_DESCRIPTION = (
    "PIPELEX-API EXTENSION (not part of the MTHDS Protocol) — request the orchestration mode (the backend) "
    "for this run. An OPEN string token: `direct` (in-process, the base default), `temporal`, and any other "
    "plugin-provided token are accepted; an unregistered token is refused at dispatch. The delivery axis "
    "(blocking vs fire-and-forget) is endpoint-set, never requestable. Honored ONLY when the deployment sets "
    "`allow_request_orchestration_mode_override = true` in its `api.toml`; otherwise a token that differs from "
    "the deployment default is refused with a 422 `pipelex.deployment.orchestration_override_forbidden`. Omit it to use "
    "the deployment default."
)


_ALLOWED_CALLBACK_SCHEMES = frozenset({"http", "https"})

# The marker that opens a URL's authority, where it names its host.
_AUTHORITY_MARKER = "//"


def _opens_authority(*, url: str, scheme: str) -> bool:
    """Whether `url` opens an authority, `//` right after its scheme, or at its start when it names none.

    Read for a URL whose authority `urlparse` found empty, which it reads the same with `//` or without: `file:///x`
    opens an empty authority behind a scheme the SSRF rule refuses, while `file:/x`, or `example.com:8080/hook`, whose
    host `urlparse` takes for a scheme, opens none.
    """
    remainder = url.strip()
    if scheme:
        remainder = remainder[len(scheme) + 1 :]
    return remainder.startswith(_AUTHORITY_MARKER)


def _refused_host_error(*, host: str) -> CallbackUrlRefusedError:
    """The SSRF rule's refusal of a callback URL naming `host`, stating the class of destination its event names."""
    msg = f"callback URL host {host!r} is not allowed (private/loopback/metadata addresses are blocked)"
    return CallbackUrlRefusedError(msg).with_security_target_class(classify_disallowed_host(host))


class PipelineApiExtras(BaseModel):
    """Validates the API-server-only fields on `/execute` and `/start` requests.

    `pipeline_run_id` is the protocol's optional start arg, which this server honors
    on `/execute` too; `callback_urls` is THIS server's extension, the caller's
    webhooks (the MTHDS Protocol defines no completion channel — extension args
    are defined and handled by the implementation that owns them). The upstream
    protocol models don't know about `callback_urls`.

    `storage_scope`, `read_scope`, `analytics_groups`, `method_key`, `capture_pipe_codes`, `max_declared_item_count`,
    `max_loop_turns` and `template_bindings` are the host-computed run context: data a multi-tenant host knows about its own tenancy and sends
    in the body, as opposed to the caller's identity, which arrives on a trusted header. The runtime carries them opaquely
    and validates them again at its own seam. `/start` reads one more, `validated_runtime_version`
    (`PipelineApiStartExtras`).
    """

    model_config = ConfigDict(extra="ignore")

    pipeline_run_id: str | None = None
    callback_urls: list[str] | None = Field(default=None, max_length=MAX_CALLBACK_URLS)
    orchestration_mode: str | None = Field(default=None, description=_ORCHESTRATION_MODE_DESCRIPTION)
    storage_scope: str | None = Field(default=None, description=_STORAGE_SCOPE_DESCRIPTION)
    read_scope: str | None = Field(default=None, description=_READ_SCOPE_DESCRIPTION)
    analytics_groups: dict[str, str] | None = Field(default=None, description=_ANALYTICS_GROUPS_DESCRIPTION)
    method_key: str | None = Field(default=None, description=_METHOD_KEY_DESCRIPTION)
    capture_pipe_codes: bool | None = Field(default=None, description=_CAPTURE_PIPE_CODES_DESCRIPTION)
    max_declared_item_count: RequestMaxDeclaredItemCount = max_declared_item_count_field()
    max_loop_turns: int | None = Field(default=None, strict=True, ge=1, description=_MAX_LOOP_TURNS_DESCRIPTION)
    template_bindings: list[TemplateBinding] | None = Field(default=None, description=_TEMPLATE_BINDINGS_DESCRIPTION)

    @field_validator("method_key")
    @classmethod
    def _validate_method_key(cls, value: str | None) -> str | None:
        """Refuse a malformed method key at the WIRE, with the runtime's own rule for a run's method id, before a method is fetched."""
        if value is None:
            return None
        return validate_method_id(value=value)

    @field_validator("pipeline_run_id")
    @classmethod
    def _validate_pipeline_run_id(cls, value: str | None) -> str | None:
        """Refuse a malformed run id at the WIRE, with the runtime's own rule, before anything registers.

        `RunMetadata` applies the same rule at the runtime's seam, so this is a second gate rather than the only one;
        it is the one that answers the caller with a 422 naming the field on both run routes.
        """
        if value is None:
            return None
        return validate_pipeline_run_id(value=value)

    @field_validator("read_scope")
    @classmethod
    def _validate_read_scope(cls, value: str | None) -> str | None:
        """Refuse a malformed read scope at the WIRE, with the runtime's own segment rule.

        Its relation to the storage scope is checked once both are resolved, since either may
        fall back to the caller's id (`pipelex_api.routes.pipelex.pipeline._resolve_run_scopes`).
        """
        if value is None:
            return None
        return validate_read_scope(value=value)

    @field_validator("storage_scope")
    @classmethod
    def _validate_storage_scope(cls, value: str | None) -> str | None:
        """Reject a traversal at the WIRE, not just at `JobMetadata`.

        `validate_storage_scope` guards the runtime seam too, so this is a
        second gate rather than the only one — but it is the one that answers a
        bad request with a 422 naming the field, instead of a 500 from deep in
        the run. The value becomes a storage key prefix, so a `..` in it escapes
        the tenant it is supposed to confine.
        """
        if value is None:
            return None
        return validate_storage_scope(value=value)

    @field_validator("template_bindings")
    @classmethod
    def _validate_template_bindings(cls, value: list[TemplateBinding] | None) -> list[TemplateBinding] | None:
        """Refuse a list binding two files to one role and format, or past its bound, at the WIRE, with the runtime's own rule."""
        if value is None:
            return None
        return validate_template_bindings(value=value)

    @field_validator("analytics_groups")
    @classmethod
    def _validate_analytics_groups(cls, value: dict[str, str] | None) -> dict[str, str] | None:
        """Refuse a malformed mapping at the WIRE, with the runtime's own rules.

        The runtime validates the mapping again at the top of `pipeline_run_setup`
        and on `RunMetadata`, so this is not the only gate. It is the one that
        answers with a 422 naming the field before a method is fetched or a
        library loaded. The rules are imported rather than restated: a second
        spelling of the charset here would drift from the one the runtime
        enforces, and the drift would surface as a 500 from inside the run.
        """
        if value is None:
            return None
        return validate_run_extras(value=value)

    @field_validator("callback_urls")
    @classmethod
    def _validate_callback_urls(cls, value: list[str] | None) -> list[str] | None:
        if not value:
            return value
        for url in value:
            if not url:
                msg = "callback_urls must be non-empty strings"
                raise ValueError(msg)
            if len(url) > MAX_CALLBACK_URL_LEN:
                msg = f"callback URL exceeds {MAX_CALLBACK_URL_LEN} chars"
                raise ValueError(msg)
            parsed = urlparse(url)
            # A URL that opens no authority, no scheme or no host is malformed, the shape of the field, which a plain
            # `ValueError` refuses with no security event: `example.com:8080/hook` or `localhost:3000/cb` opens no
            # authority, and `urlparse` takes its host for a scheme, which is no scheme the rule refuses. A scheme other
            # than http or https, and a host the SSRF rule refuses, are a security rule's refusals, so each states the
            # class of destination its security event names.
            if not parsed.netloc and not _opens_authority(url=url, scheme=parsed.scheme):
                msg = "callback URL must be an absolute http or https URL, naming its host after '//'"
                raise ValueError(msg)
            host = parsed.hostname
            # A host of dots alone, such as `.`, is empty once the SSRF rule drops a trailing dot, so it names no host
            # either, and no class of destination a security event could state.
            if not parsed.scheme:
                # A scheme-relative URL, `//host/path`, names a host but no scheme: a host the SSRF rule refuses is still
                # that rule's refusal, classed by the host, and any other leaves the URL malformed.
                if host and host.rstrip(".") and is_disallowed_host(host):
                    raise _refused_host_error(host=host)
                msg = "callback URL must be an absolute http or https URL, starting with its scheme"
                raise ValueError(msg)
            if parsed.scheme not in _ALLOWED_CALLBACK_SCHEMES:
                msg = f"callback URL scheme must be http or https (got {parsed.scheme!r})"
                raise CallbackUrlRefusedError(msg).with_security_target_class(SecurityTargetClass.SCHEME)
            if not host or not host.rstrip("."):
                msg = "callback URL must name a host"
                raise ValueError(msg)
            # The runtime's own SSRF rule, the one the delivery-time guard applies when the webhook fires
            # (`pipelex.tools.network.host_rules`), so a spelling the guard refuses at fire time, an uppercase or
            # trailing-dot alias or a carrier-grade NAT address, is refused here first, before a malicious client can
            # aim a webhook at an internal service or a cloud metadata endpoint. Best effort: a hostname resolving to a
            # private address at fire time is not refused here, only literal IPs and the known internal names.
            if is_disallowed_host(host):
                raise _refused_host_error(host=host)
        return value


class PipelineApiStartExtras(PipelineApiExtras):
    """Validates the API-server-only fields on `/start` requests: every `/execute` extension plus the start-only ones.

    `validated_runtime_version` is the host's validation stamp for the method, which lets the orchestrator's worker skip
    validating the method again before the run. `/execute` loads the method in the request and has no worker to tell, so
    it does not read the field: on its body it is an undeclared key, ignored as any other.
    """

    validated_runtime_version: str | None = Field(
        default=None,
        description=_VALIDATED_RUNTIME_VERSION_DESCRIPTION,
        pattern=_VALIDATED_RUNTIME_VERSION_PATTERN,
        max_length=_VALIDATED_RUNTIME_VERSION_MAX_LENGTH,
    )


class PipelexApiStartRequest(StartRequest):
    """Documented body of `POST /start` — the protocol's `StartRequest` plus THIS server's extensions.

    Used only to publish the OpenAPI request schema: the protocol model no
    longer advertises implementation extensions, so this server documents the
    ones it implements itself. Wire validation happens in `PipelineApiStartExtras`.
    """

    callback_urls: list[str] | None = Field(default=None, description=_CALLBACK_URLS_DESCRIPTION)
    orchestration_mode: str | None = Field(default=None, description=_ORCHESTRATION_MODE_DESCRIPTION)
    storage_scope: str | None = Field(default=None, description=_STORAGE_SCOPE_DESCRIPTION)
    read_scope: str | None = Field(default=None, description=_READ_SCOPE_DESCRIPTION)
    analytics_groups: dict[str, str] | None = Field(default=None, description=_ANALYTICS_GROUPS_DESCRIPTION)
    method_key: str | None = Field(default=None, description=_METHOD_KEY_DESCRIPTION)
    capture_pipe_codes: bool | None = Field(default=None, description=_CAPTURE_PIPE_CODES_DESCRIPTION)
    max_declared_item_count: RequestMaxDeclaredItemCount = max_declared_item_count_field()
    max_loop_turns: int | None = Field(default=None, strict=True, ge=1, description=_MAX_LOOP_TURNS_DESCRIPTION)
    template_bindings: list[TemplateBinding] | None = Field(default=None, description=_TEMPLATE_BINDINGS_DESCRIPTION)
    validated_runtime_version: str | None = Field(
        default=None,
        description=_VALIDATED_RUNTIME_VERSION_DESCRIPTION,
        pattern=_VALIDATED_RUNTIME_VERSION_PATTERN,
        max_length=_VALIDATED_RUNTIME_VERSION_MAX_LENGTH,
    )


class PipelexApiExecuteRequest(RunRequest):
    """Documented body of `POST /execute` — the protocol's `RunRequest` plus THIS server's run extensions.

    Used only to publish the OpenAPI request schema: `/execute` reads the body through the raw
    `Request` (plain JSON, parsed by the route), so FastAPI cannot infer the body type; this model documents the
    extensions the route actually honors (`pipeline_run_id`, `callback_urls`, `orchestration_mode`, `storage_scope`,
    `read_scope`, `analytics_groups`, `method_key`, `capture_pipe_codes`, `max_declared_item_count`, `max_loop_turns`,
    `template_bindings`, all parsed by `PipelineApiExtras`).
    """

    pipeline_run_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=PIPELINE_RUN_ID_MAX_LENGTH,
        pattern=_PIPELINE_RUN_ID_SCHEMA_PATTERN,
        description=_EXECUTE_PIPELINE_RUN_ID_DESCRIPTION,
    )
    callback_urls: list[str] | None = Field(default=None, description=_CALLBACK_URLS_DESCRIPTION)
    orchestration_mode: str | None = Field(default=None, description=_ORCHESTRATION_MODE_DESCRIPTION)
    storage_scope: str | None = Field(default=None, description=_STORAGE_SCOPE_DESCRIPTION)
    read_scope: str | None = Field(default=None, description=_READ_SCOPE_DESCRIPTION)
    analytics_groups: dict[str, str] | None = Field(default=None, description=_ANALYTICS_GROUPS_DESCRIPTION)
    method_key: str | None = Field(default=None, description=_METHOD_KEY_DESCRIPTION)
    capture_pipe_codes: bool | None = Field(default=None, description=_CAPTURE_PIPE_CODES_DESCRIPTION)
    max_declared_item_count: RequestMaxDeclaredItemCount = max_declared_item_count_field()
    max_loop_turns: int | None = Field(default=None, strict=True, ge=1, description=_MAX_LOOP_TURNS_DESCRIPTION)
    template_bindings: list[TemplateBinding] | None = Field(default=None, description=_TEMPLATE_BINDINGS_DESCRIPTION)


class PipeOutputWire(PipeOutput):
    """`PipeOutput` as it crosses the client boundary: usages trimmed to wire records.

    The route applies pipelex's `apply_tokens_usage_wire_shape` to the response dump, so
    `tokens_usages` carries flat `TokensUsageRecord`s — not the internal usage models with
    their `job_metadata` plumbing and `unit_costs` rate table.

    Its `*_error` fields, the notes on the parts the run could not build, are worded for the
    reader: the operator reads the failure's own message, a caller a sentence naming the part.
    """

    # Narrows the inherited `list[AnyTokensUsage] | None`. `list` is invariant, so neither
    # type checker accepts the override; this is a schema declaration, not an assignment a
    # `cast()` could carry.
    tokens_usages: list[TokensUsageRecord] | None = None  # type: ignore[assignment]


_METHOD_PROVENANCE_DESCRIPTION = (
    "PIPELEX-API EXTENSION (not part of the MTHDS Protocol) — provenance of a `method_ref` run: the package's "
    "resolved full address, the requested tag (null for a bare address), the commit SHA that was actually "
    "fetched, the digest of the method tree the run loaded, and the `display_name` the package's manifest declares "
    "(null when it declares none). The SHA is what keeps the run explainable when a tag moves. Absent (or null) for "
    "runs from inline source or a bundle."
)


class PipelexApiExecuteResponse(PipelexRunResultExecute):
    """Documented 200 body of `POST /execute` — the run result with the wire-shaped `pipe_output`.

    Used only to publish the OpenAPI response schema. `/execute` returns a `JSONResponse`
    built from the trimmed dump, so FastAPI never serializes through this model; declaring it
    is what keeps the published artifact honest about what the route actually emits
    (`method_provenance` is attached to the dump by the route for `method_ref` runs, and is
    absent otherwise).
    """

    pipe_output: PipeOutputWire  # type: ignore[assignment]
    method_provenance: MethodProvenance | None = Field(default=None, description=_METHOD_PROVENANCE_DESCRIPTION)


class PipelexApiStartResponse(PipelexRunResultStart):
    """The 202 body of `POST /start` — the protocol's start ack plus this server's `method_provenance` extension.

    Unlike its `/execute` counterpart this model IS what the route returns (FastAPI serializes
    through it): the ack is small, so wrapping it costs nothing and keeps the artifact and the
    wire in lockstep. `method_provenance` is populated for `method_ref` runs and null otherwise.
    """

    method_provenance: MethodProvenance | None = Field(default=None, description=_METHOD_PROVENANCE_DESCRIPTION)


_TREE_READ_SCOPE_DESCRIPTION = (
    "PIPELEX-API EXTENSION (not part of the MTHDS Protocol) — the scope the request reads the method under, as a run's "
    "`read_scope`: a multi-tenant host sends the one of the organization it serves. A hash entry of `files` resolves in "
    "that scope's blob store, and the tree the request read is recorded there, so a later request can send it by hash. "
    "Omit it and a hash entry resolves in the caller's own id's store, and nothing is recorded."
)


class MethodTreeRequest(BaseModel):
    """The method selector of the crate routes (`/resolve`, `/codegen`, `/pipe-io`): a tree sent in `files` XOR a `method_ref`.

    Exactly one of the two must be provided — both or neither is a request-shape 422. The tree is the MTHDS standard's
    map of file entries, read from the request's raw JSON text exactly as `/validate` and the run routes read it
    (`pipelex_api.method_tree_request`), with the `dependencies` it carries and the `resources` that join it. An
    **address-form** `method_ref` (`github.com/<owner>/<repo>[/<selector>][@<tag>]`) is resolved by this server through
    the run routes' fetch path: the package's tree is read from its commit's git objects, with the packages it ships
    under `.mthds/methods/`. The **registry form** (any non-address reference) stays reserved, a 422
    `request.unsupported`, until server-side method-registry resolution exists. Either way the method is held to the run routes' Python policy:
    custom `.py` only on a sandbox-hosted deployment, and no Python structure class at all.
    """

    # Documents the wire only: the route reads the map from the request's raw JSON text, never from this field.
    files: Annotated[dict[str, FileEntry] | None, SkipValidation] = Field(
        default=None,
        description=f"{FILES_FIELD_DESCRIPTION} Exactly one of `files` / `method_ref`.",
    )
    dependencies: Annotated[dict[str, dict[str, FileEntry]] | None, SkipValidation] = Field(default=None, description=DEPENDENCIES_FIELD_DESCRIPTION)
    method_ref: str | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_METHOD_REF_LEN,
        description=(
            "PIPELEX-API EXTENSION (not part of the MTHDS Protocol) — a published method by reference, instead of its tree. "
            "Address form (`github.com/<owner>/<repo>[/<selector>][@<tag>]`) is fetched and read as a `files` tree is, "
            "through the same path as a `method_ref` run; the registry form stays reserved (a 422 `request.unsupported` "
            "until a method registry exists). Exactly one of `files` / `method_ref`."
        ),
    )
    resources: dict[str, str] | None = Field(default=None, description=TREE_ROUTE_RESOURCES_FIELD_DESCRIPTION)
    max_declared_item_count: RequestMaxDeclaredItemCount = max_declared_item_count_field()
    read_scope: str | None = Field(default=None, description=_TREE_READ_SCOPE_DESCRIPTION)

    @field_validator("read_scope")
    @classmethod
    def _validate_read_scope(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_read_scope(value=value)

    @model_validator(mode="after")
    def _exactly_one_selector(self) -> Self:
        # Each refusal names the field to change: the second selector when both are sent, the first when none is.
        if (self.files is None) == (self.method_ref is None):
            msg = "provide exactly one of `files` or `method_ref`"
            raise RequestFieldConflictError(msg, field="method_ref" if self.method_ref is not None else "files")
        if self.dependencies is not None and self.files is None:
            msg = "`dependencies` accompany the method's own `files`"
            raise RequestFieldConflictError(msg, field="dependencies")
        if self.resources and self.method_ref is not None:
            msg = "resources accompany a method sent in `files`; a method_ref's files are the package's own"
            raise RequestFieldConflictError(msg, field="resources")
        return self


class MethodTreePipeRequest(MethodTreeRequest):
    """The base of a per-pipe route's request (`/pipe-io`): the method selector plus a pipe selector.

    The pipe selector is the **qualified** ref `domain.pipe_code`, mirroring `pipelex codegen inputs
    --pipe`. It is optional, and an omitted selector defaults to the pipe a run naming none starts at,
    by the MTHDS protocol's rule: the `main_pipe` of the `METHODS.toml` at the method tree's root (a
    fetched package's manifest, or one sent in `files`), in a domain exporting it, or, in a method with
    no manifest, the one `main_pipe` its bundles declare, which is what a single-bundle caller almost
    always wants. A method with no such pipe, its manifest declaring no `main_pipe` for one, has no
    default, so a route that needs one pipe refuses the omitted selector with the 422 the run answers
    (`crate_ops.select_default_pipe`), never the request-shape `request.invalid` of a malformed body.
    """

    pipe_ref: str | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_PIPE_CODE_LEN,
        description=(
            "Qualified pipe ref (`domain.pipe_code`) to select. Optional — defaults to the pipe a run naming none starts at: the "
            "`main_pipe` of the `METHODS.toml` at the method tree's root, in a domain exporting it, or, in a method with no "
            "manifest, the one `main_pipe` its bundles declare. A method with no such pipe, its manifest declaring no "
            "`main_pipe` for one, requires it unless `all_pipes` is set."
        ),
    )


ALLOW_SIGNATURES_DESCRIPTION = (
    "When true, the validation sweep tolerates unimplemented pipe signatures instead of rejecting the "
    "bundle (signatures dry-run trivially by minting a mock). Defaults to false (strict)."
)
"""Used by `/validate`, the one route that runs the dry-run sweep: the flag only parameterizes that sweep,
so the static crate routes do not accept it."""


class MthdsContentsRequest(BaseModel):
    """The `POST /validate` request envelope: one of `mthds_contents`, `files` and `method_ref`, plus the sweep's `allow_signatures`.

    `/validate` uses it through this class (its `ValidateRequest` subclass adds a parallel
    `mthds_sources` for per-file source labels), and the run routes `/execute` and `/start` carry the
    same `mthds_contents` and `files` fields independently on `RunRequest`. The Pipelex-API extension
    routes (`/resolve`, `/codegen`, `/pipe-io`) take the same `files` tree through
    `MethodTreeRequest`, XOR a `method_ref`, with no inline `mthds_contents`. `method_ref` is this
    server's layer-2 extension — an address is resolved by the runner, so validate-by-address
    belongs here (the hosted-only `method_id` does not).
    """

    mthds_contents: InlineMthdsContents | None = Field(
        default=None,
        min_length=1,
        description=(
            f"{MTHDS_CONTENTS_RETIRING_NOTE} MTHDS contents to load (always an array, even for a single file). "
            "Exactly one of `mthds_contents` / `files` / `method_ref`."
        ),
    )
    # Documents the wire only: the route reads the map from the request's raw JSON text, never from this field.
    files: Annotated[dict[str, FileEntry] | None, SkipValidation] = Field(
        default=None,
        description=(
            f"{FILES_FIELD_DESCRIPTION} The whole tree is validated, its Python included, by syntax. "
            "Exactly one of `mthds_contents` / `files` / `method_ref`."
        ),
    )
    dependencies: Annotated[dict[str, dict[str, FileEntry]] | None, SkipValidation] = Field(default=None, description=DEPENDENCIES_FIELD_DESCRIPTION)
    method_ref: str | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_METHOD_REF_LEN,
        description=(
            "PIPELEX-API EXTENSION (not part of the MTHDS Protocol) — validate a published method by reference "
            "instead of inline contents. Address form: `github.com/<owner>/<repo>[/<selector>][@<tag>]`, resolved by "
            "THIS runner through the same fetch path as a `method_ref` run; the package's tree, read from its commit, is "
            "validated as a `files` tree is. Exactly one of `mthds_contents` / `files` / "
            "`method_ref`. A resolution failure (fetch, package location, the custom-Python policy) is a non-2xx "
            "`problem+json` — never an `is_valid: false` verdict, which is reserved for actual MTHDS content."
        ),
    )
    allow_signatures: bool = Field(default=False, description=ALLOW_SIGNATURES_DESCRIPTION)

    @model_validator(mode="after")
    def _exactly_one_content_selector(self) -> Self:
        # Strict XOR (the addressing design's tooling-route rule): a stateless diagnostic call
        # has no linkage slot, so a second selector could only be ignored — refuse it instead.
        # Each refusal names the field to change: the second selector sent, or the first when none is.
        sent = [
            name
            for name, selector in (("mthds_contents", self.mthds_contents), ("files", self.files), ("method_ref", self.method_ref))
            if selector is not None
        ]
        if len(sent) != 1:
            msg = "provide exactly one of `mthds_contents`, `files` or `method_ref`"
            raise RequestFieldConflictError(msg, field=sent[1] if sent else "mthds_contents")
        if self.dependencies is not None and self.files is None:
            msg = "`dependencies` accompany the method's own `files`"
            raise RequestFieldConflictError(msg, field="dependencies")
        return self
