"""The read scope's check: may this run read the URL a value carries?

A run reads whatever URL its values carry, and a value can carry any URL its method chose — a
construct that assembles one from plain text, a model's structured output, a function's result.
Policing where values are born is hopeless, so the rule is enforced where they are read: in the
content-generation leaves, before the dry-run branch and before any worker is built, and at the
input seam, before an input is uploaded or linked. See `pipelex.system.storage_scope` for where
the read scope comes from.

On a run that carries a read scope:

- a ``pipelex-storage://`` key is read only when it lies under the read scope, compared segment by
  segment, and none of its segments is empty, ``.`` or ``..``;
- a bare path or a ``file://`` URI is never read, and neither is anything ``resolve_uri`` takes
  for a local path, such as a URL in a scheme it does not know;
- ``https://``, ``http://`` and a base64 ``data:`` URL are untouched: a data URL carries its own bytes,
  and an outbound fetch is the SSRF guard's concern. A ``data:`` URL that is not base64 is refused as
  a URL in a form the runtime does not read.

A run without a read scope reads exactly as it always did. In a dry run on mock inputs, the addresses the
caller gave are checked, and the others have a stand-in (`pipelex.system.read_stand_ins`).

The check performs no IO, so a refusal says nothing about whether the file exists.
"""

from pydantic import BaseModel, ConfigDict

from pipelex.system.read_stand_ins import get_read_stand_ins_for
from pipelex.system.storage_scope import is_key_within_read_scope
from pipelex.tools.storage.storage_provider_abstract import PIPELEX_STORAGE_SCHEME
from pipelex.tools.uri.data_url_exceptions import DataUrlError
from pipelex.tools.uri.exceptions import UriReadRefusalReason, UriReadRefusedError
from pipelex.tools.uri.resolved_uri import ResolvedBase64DataUrl, ResolvedHttpUrl, ResolvedLocalPath, ResolvedPipelexStorage
from pipelex.tools.uri.uri_resolver import resolve_uri


class UriReference(BaseModel):
    """A URL a payload will read, and where it sits, for a refusal to name.

    A frozen model, so a host runtime carries a list of them across its activity boundary, into the leaf that loads the
    stored texts a prompt or a condition reads (`ContentGeneratorProtocol.load_stored_texts`), as it carries any payload.

    Attributes:
        uri: The URL the payload will read.
        position: Where the URL sits, in the caller's words: "image 2 of the prompt", "the document to extract".
        input_name: The input whose value the URL is, when the reader knows it, which a refusal to read it names.
        json_tree_count: How many values will parse the text at the URL as JSON, each into a tree of its own, which the
            leaf asks the work policy about before it answers the text: whoever parses it may be workflow code, which
            cannot ask.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    uri: str
    position: str
    input_name: str | None = None
    json_tree_count: int = 0


def authorize_uri_read(*, uri: str, read_scope: str | None, position: str, input_name: str | None = None, field: str | None = None) -> None:
    """Refuse the read of `uri` if the run's read scope does not allow it.

    Args:
        uri: The URL about to be read.
        read_scope: The run's read scope, ``None`` for an unscoped run, which reads everything.
        position: Where the URL sits, named in the refusal instead of the URL itself.
        input_name: The run input whose file the URL is, when it is one, which the refusal names as its ``input``: the
            root of the file's path, never the path itself.
        field: The path from that input down to the file, the input included, such as ``documents[1]``, which the
            refusal's location names as its ``field``.

    Raises:
        UriReadRefusedError: the URL is a storage key outside the read scope, or a local path.
    """
    if read_scope is None or get_read_stand_ins_for(address=uri) is not None:
        return
    reason: UriReadRefusalReason
    try:
        resolved_uri = resolve_uri(uri)
    except DataUrlError as exc:
        # A data URL no reader takes, such as one that is not base64, is a URL in a form this runtime does not read.
        reason = UriReadRefusalReason.LOCAL_PATH
        msg = f"Refused to read {position}: {reason.desc}. Pass the file as an input of the run, or upload it first."
        raise UriReadRefusedError(msg, reason=reason, input_name=input_name, field=field) from exc
    match resolved_uri:
        case ResolvedHttpUrl() | ResolvedBase64DataUrl():
            return
        case ResolvedPipelexStorage():
            key = resolved_uri.storage_uri.removeprefix(PIPELEX_STORAGE_SCHEME)
            if is_key_within_read_scope(key=key, read_scope=read_scope):
                return
            reason = UriReadRefusalReason.FOREIGN_STORAGE_KEY
        case ResolvedLocalPath():
            reason = UriReadRefusalReason.LOCAL_PATH
    msg = f"Refused to read {position}: {reason.desc}. Pass the file as an input of the run, or upload it first."
    raise UriReadRefusedError(msg, reason=reason, input_name=input_name, field=field)


def authorize_uri_reads(*, uri_references: list[UriReference], read_scope: str | None) -> None:
    """Refuse the first of `uri_references` the run's read scope does not allow.

    Raises:
        UriReadRefusedError: one of the URLs is a storage key outside the read scope, or a local path.
    """
    for uri_reference in uri_references:
        authorize_uri_read(uri=uri_reference.uri, read_scope=read_scope, position=uri_reference.position, input_name=uri_reference.input_name)
