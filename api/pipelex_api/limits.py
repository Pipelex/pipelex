"""Centralized, env-tunable size limits for incoming requests.

Every endpoint that accepts user-supplied content bounds it via constants
imported from this module. Values are read once at import time — change
requires a process restart.
"""

from pipelex.system.environment import get_positive_int_env

from pipelex_api.exceptions import ApiBootConfigError

DEFAULT_MAX_REQUEST_BODY_MIB = 100
DEFAULT_MAX_MTHDS_FILE_KIB = 1024  # 1 MiB per .mthds file
DEFAULT_MAX_PIPE_CODE_LEN = 256
MAX_METHOD_REF_LEN = 512  # `method_ref` selector strings; a fixed schema bound, not env-tunable
# How deep the arrays and objects of a JSON request body may nest, the body's own envelope included
# (`{"inputs": {"x": [1]}}` nests three levels). Every route checks it before parsing, with
# `pipelex_api.json_body`, because how deep `json.loads` can recurse depends on the interpreter and,
# from Python 3.14, on the thread's stack size. Real inputs nest a few dozen levels at most. The bound
# also sits well below pydantic's own JSON parser, which refuses a document nested past 200 levels and
# reads a run's inputs again downstream, a few envelope levels deeper, where a transported PipeFunc
# request and the trace event logs are parsed. A fixed bound, not env-tunable: raising it would hand the
# parser's stack back to the caller.
MAX_JSON_NESTING_DEPTH = 128
DEFAULT_MAX_CALLBACK_URLS = 5
DEFAULT_MAX_CALLBACK_URL_LEN = 2048
DEFAULT_MAX_BUNDLE_FILES = 128  # members of a `bundle_b64` archive, its shipped packages' files included
DEFAULT_MAX_BUNDLE_TOTAL_KIB = 8 * 1024  # 8 MiB decompressed across the whole bundle (zip-bomb guard)
DEFAULT_MAX_RESOURCES_PER_REQUEST = 32  # files submitted with a bundle that its steps read (`resources`)
DEFAULT_MAX_RESOURCE_FILE_KIB = 5 * 1024  # 5 MiB decoded per submitted file, such as an office template
DEFAULT_MAX_RESOURCES_TOTAL_KIB = 10 * 1024  # 10 MiB decoded across a request's submitted files
# A method tree a request sends (`files`, each tree of `dependencies`, a `bundle_b64` archive) or fetches by `method_ref`,
# whatever form its files travel in: inline, Base64 or by hash. The request body bounds only the inline entries.
DEFAULT_MAX_METHOD_TREE_FILES = 1000
DEFAULT_MAX_METHOD_TREE_TOTAL_KIB = 64 * 1024  # 64 MiB across the files of one tree
DEFAULT_MAX_METHOD_TREE_FILE_KIB = 32 * 1024  # 32 MiB for one file of a tree, and for one blob uploaded
# Every tree one request carries together, the method's own and its dependency trees, beside each tree's own limits.
DEFAULT_MAX_METHOD_DEPENDENCIES = 32  # dependency trees beside the method's own
DEFAULT_MAX_METHOD_REQUEST_TOTAL_KIB = 128 * 1024  # 128 MiB across the method's tree and its dependency trees
DEFAULT_BLOB_UPLOAD_URL_TTL_SECONDS = 3600  # how long an upload target `POST /v1/blobs/missing` names stays valid
DEFAULT_STORAGE_LINK_TTL_SECONDS = 900  # how long a download link `POST /v1/resolve-storage-url/bulk` resolves to stays valid
# The longest a signed link may stay valid, seven days, as for an S3 presigned URL. A fixed cap, not env-tunable: a link's
# expiry must stay within the digits `pipelex_api.signed_links` accepts, and a longer-lived link is a standing credential.
MAX_SIGNED_LINK_TTL_SECONDS = 7 * 24 * 3600
DEFAULT_MAX_METHOD_CACHE_CLONES = 64  # cached method-package clones (one per resolved commit SHA and package)
DEFAULT_MAX_METHOD_CACHE_TOTAL_KIB = 512 * 1024  # 512 MiB across all cached clones
DEFAULT_MAX_METHOD_CACHE_AGE_HOURS = 24  # a cached clone unused for this long is evicted
# The `method_ref` fetches one caller may have running or waiting for a fetch thread at once, past which a new one is
# answered 429, and how long a request waits for its whole fetch, its wait for a thread included, before it is answered
# 503 `runtime.unavailable`. A fetch takes seconds, so one caller's ordinary requests reach neither.
DEFAULT_MAX_METHOD_FETCHES_PER_CALLER = 64
DEFAULT_METHOD_FETCH_DEADLINE_SECONDS = 300


MAX_REQUEST_BODY_MIB = get_positive_int_env(env_var="MAX_REQUEST_BODY_MIB", default=DEFAULT_MAX_REQUEST_BODY_MIB)
MAX_REQUEST_BODY_BYTES = MAX_REQUEST_BODY_MIB * 1024 * 1024

MAX_MTHDS_FILE_BYTES = get_positive_int_env(env_var="MAX_MTHDS_FILE_KIB", default=DEFAULT_MAX_MTHDS_FILE_KIB) * 1024

# The body of `POST /lint` and `POST /format`, which carry one .mthds file. JSON writes one byte of a string as at most six,
# a control character escaped as `\u0000`, so the body of a file at `MAX_MTHDS_FILE_BYTES` stays within six times that,
# and the margin holds the envelope beside it: `source`, `options` and the keys. Derived from the file limit, so raising
# `MAX_MTHDS_FILE_KIB` raises it too.
MTHDS_TOOL_BODY_ESCAPE_FACTOR = 6
MTHDS_TOOL_BODY_MARGIN_BYTES = 64 * 1024
MAX_MTHDS_TOOL_BODY_BYTES = MTHDS_TOOL_BODY_ESCAPE_FACTOR * MAX_MTHDS_FILE_BYTES + MTHDS_TOOL_BODY_MARGIN_BYTES
# The file `POST /format` answers with. Formatting a file indents its nested values, so the answer can be larger than the
# file it formats, and this bounds it. Its default is a multiple of the file limit, far past what formatting a real file
# adds, and follows `MAX_MTHDS_FILE_KIB` unless it is set itself.
DEFAULT_FORMATTED_MTHDS_FILE_FACTOR = 8
MAX_FORMATTED_MTHDS_BYTES = (
    get_positive_int_env(env_var="MAX_FORMATTED_MTHDS_KIB", default=DEFAULT_FORMATTED_MTHDS_FILE_FACTOR * MAX_MTHDS_FILE_BYTES // 1024) * 1024
)
# The longest `indent_string` option `POST /format` takes, in characters: a tab, or the spaces of one indentation level.
# A fixed bound, not env-tunable: the formatter writes the string once per nesting level on every line it indents.
MAX_FORMAT_INDENT_CHARS = 16
# How many `POST /lint` and `POST /format` calls may wait in a process for one of its MTHDS tool threads, beside the calls
# those threads are running. Each waiting call holds its request and the file it carries until a thread takes it, so past
# this many a new call is refused with a 503 the caller can send again. Counted per process, as the threads are.
DEFAULT_MAX_WAITING_MTHDS_TOOL_CALLS = 64
MAX_WAITING_MTHDS_TOOL_CALLS = get_positive_int_env(env_var="MAX_WAITING_MTHDS_TOOL_CALLS", default=DEFAULT_MAX_WAITING_MTHDS_TOOL_CALLS)
MAX_PIPE_CODE_LEN = get_positive_int_env(env_var="MAX_PIPE_CODE_LEN", default=DEFAULT_MAX_PIPE_CODE_LEN)

MAX_CALLBACK_URLS = get_positive_int_env(env_var="MAX_CALLBACK_URLS", default=DEFAULT_MAX_CALLBACK_URLS)
MAX_CALLBACK_URL_LEN = get_positive_int_env(env_var="MAX_CALLBACK_URL_LEN", default=DEFAULT_MAX_CALLBACK_URL_LEN)

MAX_BUNDLE_FILES = get_positive_int_env(env_var="MAX_BUNDLE_FILES", default=DEFAULT_MAX_BUNDLE_FILES)
MAX_BUNDLE_TOTAL_BYTES = get_positive_int_env(env_var="MAX_BUNDLE_TOTAL_KIB", default=DEFAULT_MAX_BUNDLE_TOTAL_KIB) * 1024
# The files of an inline `mthds_contents`, on every route that takes one: `/execute`, `/start` and `/validate`. It follows
# `MAX_BUNDLE_FILES` unless it is set itself, so a method takes as many files sent inline as in an archive.
MAX_MTHDS_FILES_PER_REQUEST = get_positive_int_env(env_var="MAX_MTHDS_FILES_PER_REQUEST", default=MAX_BUNDLE_FILES)

MAX_RESOURCES_PER_REQUEST = get_positive_int_env(env_var="MAX_RESOURCES_PER_REQUEST", default=DEFAULT_MAX_RESOURCES_PER_REQUEST)
MAX_RESOURCE_FILE_BYTES = get_positive_int_env(env_var="MAX_RESOURCE_FILE_KIB", default=DEFAULT_MAX_RESOURCE_FILE_KIB) * 1024
MAX_RESOURCES_TOTAL_BYTES = get_positive_int_env(env_var="MAX_RESOURCES_TOTAL_KIB", default=DEFAULT_MAX_RESOURCES_TOTAL_KIB) * 1024

MAX_METHOD_TREE_FILES = get_positive_int_env(env_var="MAX_METHOD_TREE_FILES", default=DEFAULT_MAX_METHOD_TREE_FILES)
MAX_METHOD_TREE_TOTAL_BYTES = get_positive_int_env(env_var="MAX_METHOD_TREE_TOTAL_KIB", default=DEFAULT_MAX_METHOD_TREE_TOTAL_KIB) * 1024
MAX_METHOD_TREE_FILE_BYTES = get_positive_int_env(env_var="MAX_METHOD_TREE_FILE_KIB", default=DEFAULT_MAX_METHOD_TREE_FILE_KIB) * 1024

MAX_METHOD_DEPENDENCIES = get_positive_int_env(env_var="MAX_METHOD_DEPENDENCIES", default=DEFAULT_MAX_METHOD_DEPENDENCIES)
MAX_METHOD_REQUEST_TOTAL_BYTES = get_positive_int_env(env_var="MAX_METHOD_REQUEST_TOTAL_KIB", default=DEFAULT_MAX_METHOD_REQUEST_TOTAL_KIB) * 1024


def signed_link_ttl_seconds(*, env_var: str, default: int) -> int:
    """How long a kind of signed link stays valid, read from `env_var`, refused at boot past `MAX_SIGNED_LINK_TTL_SECONDS`.

    Raises:
        ApiBootConfigError: If the variable holds more seconds than the cap, so the server refuses to start rather than
            hand out links it cannot sign or that would outlive the cap.
    """
    ttl_seconds = get_positive_int_env(env_var=env_var, default=default)
    if ttl_seconds > MAX_SIGNED_LINK_TTL_SECONDS:
        msg = (
            f"{env_var} is {ttl_seconds} seconds, over the {MAX_SIGNED_LINK_TTL_SECONDS}-second (seven-day) cap on how long "
            f"a signed link stays valid: set it to {MAX_SIGNED_LINK_TTL_SECONDS} or less, or unset it for its default of {default}."
        )
        raise ApiBootConfigError(msg)
    return ttl_seconds


BLOB_UPLOAD_URL_TTL_SECONDS = signed_link_ttl_seconds(env_var="BLOB_UPLOAD_URL_TTL_SECONDS", default=DEFAULT_BLOB_UPLOAD_URL_TTL_SECONDS)
STORAGE_LINK_TTL_SECONDS = signed_link_ttl_seconds(env_var="STORAGE_LINK_TTL_SECONDS", default=DEFAULT_STORAGE_LINK_TTL_SECONDS)


MAX_METHOD_CACHE_CLONES = get_positive_int_env(env_var="MAX_METHOD_CACHE_CLONES", default=DEFAULT_MAX_METHOD_CACHE_CLONES)
MAX_METHOD_CACHE_TOTAL_BYTES = get_positive_int_env(env_var="MAX_METHOD_CACHE_TOTAL_KIB", default=DEFAULT_MAX_METHOD_CACHE_TOTAL_KIB) * 1024
MAX_METHOD_CACHE_AGE_SECONDS = get_positive_int_env(env_var="MAX_METHOD_CACHE_AGE_HOURS", default=DEFAULT_MAX_METHOD_CACHE_AGE_HOURS) * 3600

MAX_METHOD_FETCHES_PER_CALLER = get_positive_int_env(env_var="MAX_METHOD_FETCHES_PER_CALLER", default=DEFAULT_MAX_METHOD_FETCHES_PER_CALLER)
METHOD_FETCH_DEADLINE_SECONDS = get_positive_int_env(env_var="METHOD_FETCH_DEADLINE_SECONDS", default=DEFAULT_METHOD_FETCH_DEADLINE_SECONDS)

# Standard base64 writes three bytes as four characters, padding the last group with `=`.
_BASE64_GROUP_CHARS = 4
_BASE64_GROUP_BYTES = 3


def base64_decoded_size(*, encoded: str) -> int:
    """The number of bytes a standard base64 value decodes to, read off its length without decoding it.

    The byte limits are checked against it before a value is decoded, so an oversized value is refused before it is
    expanded into memory, and the refusal states the limit and the size in bytes, as `request.too_large` does: every
    four characters carry three bytes, less one per `=` of padding. The size is exact for a value that is valid base64;
    any other value is refused as malformed once it is decoded.
    """
    padding = 2 if encoded.endswith("==") else 1 if encoded.endswith("=") else 0
    return max(0, len(encoded) * _BASE64_GROUP_BYTES // _BASE64_GROUP_CHARS - padding)
