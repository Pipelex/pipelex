import base64
import hashlib
from collections.abc import Hashable

from mthds.protocol.problem.registry import CoreCode

from pipelex import log
from pipelex.cogt.content_generation.exceptions import NeitherUrlNorDataError
from pipelex.cogt.extract.extract_output import ExtractedImageFromPage, ExtractOutput
from pipelex.cogt.extract.extracted_images_tally import ExtractedImagesTally
from pipelex.cogt.image.generated_image import GeneratedImageRawDetails
from pipelex.cogt.speech_gen.speech_gen_models import GeneratedSpeech
from pipelex.config import get_config
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.markdown_content import MarkdownContent
from pipelex.core.stuffs.page_content import PageContent
from pipelex.core.stuffs.stored_value_storer import store_large_values, store_value_if_large
from pipelex.core.stuffs.text_and_images_content import TextAndImagesContent
from pipelex.core.stuffs.text_content import TextContent
from pipelex.system.storage_scope import GENERATED_CONTENT_LEAF
from pipelex.tools.log.error_fields import error_fields
from pipelex.tools.misc.base64_utils import extract_base64_str_from_base64_url_if_possible
from pipelex.tools.misc.exceptions import RemoteFileFetchError
from pipelex.tools.misc.file_fetch_utils import fetch_file_and_content_type_from_url_httpx
from pipelex.tools.misc.filetype_utils import UNKNOWN_FILE_TYPE, mime_type_to_extension, reported_media_type
from pipelex.tools.misc.image_utils import ImageFormat
from pipelex.tools.network.exceptions import SsrfBlockedError
from pipelex.tools.storage.storage_provider_abstract import StorageProviderAbstract


def _source_of(*, extracted_image: ExtractedImageFromPage) -> Hashable:
    """What an extracted image is read from and stored as: two images equal in it are one image shown in two places."""
    return (
        extracted_image.actual_url,
        extracted_image.base64_str,
        extracted_image.actual_url_or_prefixed_base64,
        extracted_image.actual_bytes,
        extracted_image.mime_type,
        extracted_image.image_format,
    )


class GeneratedContentFactory:
    def __init__(self, storage_provider: StorageProviderAbstract) -> None:
        self.storage_provider = storage_provider

    def _build_storage_key(
        self,
        storage_scope: str,
        *,
        sha256_hex: str,
        mime_type: str,
    ) -> str:
        """Build a storage key from the SHA-256 of the data.

        Args:
            storage_scope: The run's opaque storage prefix — see
                `pipelex.system.storage_scope`. It replaced a
                `primary_id` / `secondary_id` pair that was always
                `(user_id, pipeline_run_id)` — WHO ran the pipe, then WHICH run.
                Collapsing them into one host-supplied string is what lets a host
                key generated content by tenant instead of by uploader, without
                the runtime learning what a tenant is.
            sha256_hex: The SHA-256 of the data in lowercase hexadecimal, of
                which the key carries the first 16 digits. The caller sends the
                whole digest with the write, so the bytes are hashed once.
            mime_type: The resolved effective MIME type — the same value the
                resulting content reports. It alone decides the file extension,
                so the key can never disagree with the content's `mime_type`
                (a provider may return a different format than requested).
                Its parameters and case do not change the extension, and a type
                that yields no extension of its own gets `bin`, never another
                format's.

        Returns:
            `{storage_scope}/generated/<filename>`, where the filename is
            rendered from the configured `uri_format` (`{hash}`, `{extension}`).
        """
        hash_digest = sha256_hex[:16]

        media_type = mime_type.split(";", 1)[0].strip().lower()
        match media_type:
            case "image/jpeg" | "image/jpg":
                extension = "jpg"
            case "image/png":
                extension = "png"
            case "image/webp":
                extension = "webp"
            case _:
                # A media type this runtime does not itself produce can still arrive,
                # because a remote URL may serve one (`image/gif`, `image/svg+xml`).
                # The extension is looked up from the whole media type, so the key
                # keeps agreeing with the content type the object is stored under:
                # `image/svg+xml` makes `svg`. A subtype the MIME table does not know
                # still names itself when it is a plain token (`image/jxl` makes
                # `jxl`); anything else gets `bin`, which claims no format at all.
                # It used to get `jpg`, which put an SVG under a JPEG's name.
                extension = mime_type_to_extension(media_type)
                if extension == UNKNOWN_FILE_TYPE:
                    subtype = media_type.removeprefix("image/")
                    is_plain_image_subtype = media_type.startswith("image/") and subtype.isascii() and subtype.isalnum()
                    extension = subtype if is_plain_image_subtype else "bin"
        # The `generated/` leaf is HARDCODED, and `uri_format` renders only the
        # filename under it. It used to render the whole key, `{storage_scope}/…`,
        # which put generated bytes loose at the root of the scope while the
        # other two writers used a named leaf (`assets/` for what came in,
        # `results/` for what was delivered). Loose files belong to no leaf, so
        # nothing that lists a run's content by category could see them, and a
        # future leaf could collide with a file whose hash spelled its name.
        #
        # Config cannot supply the leaf, deliberately: a placeholder an operator
        # may omit is an invariant that does not hold. What `uri_format` still
        # decides is the filename — including any subdirectory under the leaf.
        uri_format = get_config().runtime.storage.uri_format
        filename = uri_format.format(hash=hash_digest, extension=extension)
        return f"{storage_scope}/{GENERATED_CONTENT_LEAF}/{filename}"

    async def _fetch_remote_content(self, url: str) -> tuple[bytes, str | None]:
        """Fetch the bytes at `url` and the image media type the server declared for them.

        Any `image/<subtype>` the server names is kept, not merely the three formats
        `ImageFormat` can itself produce: that enum says what this runtime generates and
        converts, which is a different question from what a remote URL is allowed to
        serve. A remote image really can be a GIF, an AVIF or a TIFF — an extract
        provider surfacing an embedded document image is the ordinary way one arrives —
        and storing such an object under `image/jpeg` because the enum does not list it
        is the confident error this whole fix exists to remove.

        What is dropped is everything that is not an image at all: the
        `application/octet-stream` of a store that never learned better, or the
        `text/html` of an error page a server dressed as a 200. So is a type that is
        not one media type, such as the `image/png, image/png` a repeated header joins
        into, and a kept type is its bare `type/subtype`.

        The URL is one a provider's answer named, so a refusal or a failure to fetch it is the provider's:
        ``security.provider_url_refused`` for a destination the SSRF guard refuses, ``provider.response_invalid``
        for a file that could not be fetched.
        """
        try:
            raw_bytes, media_type = await fetch_file_and_content_type_from_url_httpx(url)
        except SsrfBlockedError as exc:
            exc.with_error_code(CoreCode.SECURITY_PROVIDER_URL_REFUSED)
            raise
        except RemoteFileFetchError as exc:
            exc.with_error_code(CoreCode.PROVIDER_RESPONSE_INVALID)
            raise
        image_type = reported_media_type(media_type=media_type)
        if image_type and image_type.startswith("image/"):
            return raw_bytes, image_type
        return raw_bytes, None

    async def make_document_content(
        self,
        *,
        storage_scope: str,
        data: bytes,
        mime_type: str,
        filename: str,
    ) -> DocumentContent:
        """Store a produced file's bytes and return the `DocumentContent` that points at them.

        The key is `{storage_scope}/generated/{hash}/{filename}`: the hash, the first 16 hexadecimal digits of the
        bytes' SHA-256, keeps two different files with the same name apart, and ending in the human filename means
        every backend's URL, and so every download, is called `invoice-INV-2026-0142.pdf` rather than a hash. The
        whole digest goes with the write, so a storage that checks it, as S3 does, keeps it beside the file. The
        caller owns the filename's safety: it must be one name every `pipelex-storage://` reader accepts, as
        `path_safe_file_name` makes it, or a host that checks the key, such as the hosted platform, refuses to serve
        the file.
        """
        sha256_hex = hashlib.sha256(data).hexdigest()
        storage_key = f"{storage_scope}/{GENERATED_CONTENT_LEAF}/{sha256_hex[:16]}/{filename}"
        url = await self.storage_provider.store(data=data, key=storage_key, content_type=mime_type, checksum_sha256_hex=sha256_hex)
        public_url = await self.storage_provider.public_url(uri=url)
        return DocumentContent(url=url, public_url=public_url, mime_type=mime_type, filename=filename)

    async def make_audio_content(
        self,
        *,
        storage_scope: str,
        speech: GeneratedSpeech,
        source_text: str,
        is_delivered: bool = True,
    ) -> AudioContent:
        """Store generated speech and return the `Audio` that points at it, marked as speech by the text it speaks.

        The key is built from the audio's hash as an image's is, its extension from the media type the provider wrote,
        and the file is stored under that type, so the key, the stored type and the `Audio`'s `mime_type` agree.

        Speech the step delivers converted into another format (`is_delivered` False) is not the step's output: it is
        kept under the run's storage scope as `<sha256>--speech.<extension>`, beside the run's converted recordings, so
        the run's generated files hold the delivered speech alone. A purge of the run erases it with the rest.
        """
        sha256_hex = hashlib.sha256(speech.data).hexdigest()
        storage_key: str
        if is_delivered:
            storage_key = self._build_storage_key(storage_scope=storage_scope, sha256_hex=sha256_hex, mime_type=speech.mime_type)
        else:
            extension = mime_type_to_extension(speech.mime_type.split(";", 1)[0].strip().lower())
            if extension == UNKNOWN_FILE_TYPE or not extension.isascii() or not extension.isalnum():
                extension = "bin"
            storage_key = f"{storage_scope}/{sha256_hex}--speech.{extension}"
        url = await self.storage_provider.store(data=speech.data, key=storage_key, content_type=speech.mime_type, checksum_sha256_hex=sha256_hex)
        public_url = await self.storage_provider.public_url(uri=url)
        return AudioContent(
            url=url,
            public_url=public_url,
            mime_type=speech.mime_type,
            duration_seconds=speech.duration_seconds,
            source_text=source_text,
        )

    async def make_converted_speech_content(
        self,
        *,
        storage_scope: str,
        data: bytes,
        mime_type: str,
        duration_seconds: float,
        speech: AudioContent,
    ) -> AudioContent:
        """Store speech converted into the format its step asks for, and return the `Audio` the step delivers.

        Stored as the model's own speech is, keyed by the converted bytes' hash under the run's generated prefix, so it is
        one of the run's files; the `Audio` keeps the speech's title and the text it speaks.
        """
        sha256_hex = hashlib.sha256(data).hexdigest()
        storage_key = self._build_storage_key(storage_scope=storage_scope, sha256_hex=sha256_hex, mime_type=mime_type)
        url = await self.storage_provider.store(data=data, key=storage_key, content_type=mime_type, checksum_sha256_hex=sha256_hex)
        public_url = await self.storage_provider.public_url(uri=url)
        return AudioContent(
            url=url,
            public_url=public_url,
            mime_type=mime_type,
            title=speech.title,
            duration_seconds=duration_seconds,
            source_text=speech.source_text,
        )

    async def make_image_content(
        self,
        storage_scope: str,
        *,
        raw_details: GeneratedImageRawDetails,
        extracted_images: ExtractedImagesTally | None = None,
    ) -> ImageContent:
        """Store an image a provider or a renderer gave, fetching it first when it gave its URL, and return the content naming it.

        Args:
            storage_scope: The run's storage scope.
            raw_details: The image, as its bytes, its base64 text or its URL.
            extracted_images: The images of the extraction this one belongs to, whose bytes the work policy is asked about
                before they are stored; None for an image that belongs to none.

        Raises:
            WorkRefusedError: The work policy refuses the extraction's images with this one.
        """
        image_format: ImageFormat | None = None
        base64_extracted_mime_type: str | None = None
        if raw_details.image_format:
            image_format = ImageFormat(raw_details.image_format)

        # Parse the raw details into either a remote URL or actual bytes,
        # extracting the mime type embedded in a base64 data-URL when present.
        remote_url: str | None = None
        actual_bytes: bytes | None = None
        if raw_details.actual_url:
            remote_url = raw_details.actual_url
        elif raw_details.base64_str:
            actual_bytes = base64.b64decode(raw_details.base64_str)
        elif raw_details.actual_url_or_prefixed_base64:
            if raw_details.actual_url_or_prefixed_base64.startswith("http"):
                remote_url = raw_details.actual_url_or_prefixed_base64
            elif result := extract_base64_str_from_base64_url_if_possible(possibly_base64_url=raw_details.actual_url_or_prefixed_base64):
                base64_str, base64_extracted_mime_type = result
                actual_bytes = base64.b64decode(base64_str)
            else:
                msg = "No URL or base64 string could be extracted"
                raise NeitherUrlNorDataError(msg)
        elif raw_details.actual_bytes:
            actual_bytes = raw_details.actual_bytes
        else:
            msg = "No URL or bytes or image found"
            raise NeitherUrlNorDataError(msg)

        # Resolve the effective mime type ONCE, before any storage key is built:
        # what the provider actually declared about these bytes first (its reported
        # mime, then the one a base64 data-URL carries), the REQUESTED image format
        # only as a fallback, and a hardcoded default only when nothing said anything.
        # The storage-key extension and the content type the object is stored under
        # both derive from this same resolution, so key, stored type and mime cannot
        # diverge when a provider returns a different format than requested. Passing
        # it to `store` is not optional: a store that receives no content type falls
        # back to its own default (S3 answers `binary/octet-stream`), and every
        # consumer that trusts the stored type then serves the wrong one.
        #
        # A remote URL is the one case where nothing has declared anything yet, which
        # `GeneratedImageRawDetails` permits on purpose — the type is settled when the
        # bytes are downloaded, below, from the response's own `Content-Type`. That
        # answer beats the requested format and the default, and loses to a declared
        # one: storing a fetched PNG as the `image/jpeg` somebody asked for is not a
        # smaller error than storing it untyped, it is the same error made confidently.
        declared_mime_type: str | None = raw_details.mime_type or base64_extracted_mime_type
        mime_type: str
        if declared_mime_type:
            mime_type = declared_mime_type
        elif image_format:
            mime_type = image_format.as_mime_type
        else:
            mime_type = "image/jpeg"

        is_remote_url: bool
        url: str
        if remote_url:
            url = remote_url
            is_remote_url = True
        elif actual_bytes:
            if extracted_images is not None:
                extracted_images.ask_for_image(nb_bytes=len(actual_bytes))
                extracted_images.count_bytes(nb_bytes=len(actual_bytes))
            sha256_hex = hashlib.sha256(actual_bytes).hexdigest()
            storage_key = self._build_storage_key(
                storage_scope=storage_scope,
                sha256_hex=sha256_hex,
                mime_type=mime_type,
            )
            url = await self.storage_provider.store(data=actual_bytes, key=storage_key, content_type=mime_type, checksum_sha256_hex=sha256_hex)
            is_remote_url = False
        else:
            msg = "No URL or bytes found"
            raise NeitherUrlNorDataError(msg)

        public_url: str | None
        if is_remote_url and get_config().runtime.storage.is_fetch_remote_content_enabled:
            try:
                # The fetch helper converts every httpx failure into `RemoteFileFetchError`,
                # so a 404 or a timeout on a remote image degrades to keeping the URL.
                # `SsrfBlockedError` is left to fail the pipe on purpose: a provider URL that
                # resolves to a private address is not a flaky download, and degrading to
                # keeping the URL would report a refused destination as a success. With
                # `is_fetch_remote_content_enabled` off, nothing here connects to the URL,
                # so there is nothing to refuse and the URL is kept as it came.
                actual_bytes, fetched_mime_type = await self._fetch_remote_content(url=url)
            except RemoteFileFetchError as exc:
                log.warning("A generated image could not be fetched, and its remote URL was kept", fields=error_fields(exc=exc))
                public_url = url
            else:
                if extracted_images is not None:
                    extracted_images.ask_for_image(nb_bytes=len(actual_bytes))
                    extracted_images.count_bytes(nb_bytes=len(actual_bytes))
                if not declared_mime_type and fetched_mime_type:
                    mime_type = fetched_mime_type
                sha256_hex = hashlib.sha256(actual_bytes).hexdigest()
                storage_key = self._build_storage_key(
                    storage_scope=storage_scope,
                    sha256_hex=sha256_hex,
                    mime_type=mime_type,
                )
                url = await self.storage_provider.store(data=actual_bytes, key=storage_key, content_type=mime_type, checksum_sha256_hex=sha256_hex)
                public_url = await self.storage_provider.public_url(uri=url)
        elif not is_remote_url:
            public_url = await self.storage_provider.public_url(uri=url)
        else:
            public_url = url

        return ImageContent(
            url=url,
            public_url=public_url,
            width=raw_details.size.width if raw_details.size else None,
            height=raw_details.size.height if raw_details.size else None,
            mime_type=mime_type,
            caption=raw_details.caption,
        )

    async def make_text_content(self, *, storage_scope: str, text: str, output_mime_type: str, is_dry: bool) -> TextContent:
        """The content of a generated text, stored under `{storage_scope}/generated/` when past the inline threshold.

        Args:
            storage_scope: The run's storage scope.
            text: The generated text.
            output_mime_type: The MIME type of the text the step produces: `text/markdown` makes a `MarkdownContent`,
                stored as a `.md` file, and anything else a `TextContent`, stored as a `.txt` file.
            is_dry: Whether the run is a dry run, which stores nothing.

        Returns:
            The text inline, or its reference with the text kept loaded.
        """
        text_class: type[TextContent] = MarkdownContent if output_mime_type == MarkdownContent.stored_mime_type else TextContent
        text_content = text_class(text=text)
        if not is_dry:
            await store_value_if_large(text_content, storage_provider=self.storage_provider, storage_scope=storage_scope, leaf=GENERATED_CONTENT_LEAF)
        return text_content

    async def make_page_contents(
        self,
        storage_scope: str,
        *,
        extract_output: ExtractOutput,
    ) -> list[PageContent]:
        """Store the images of an extraction, fetching those it names by URL, and return its pages naming what was stored.

        An image that comes up several times is fetched and stored once, and each of its places keeps its own caption and
        size. The work policy is asked about the images before each one is fetched, and again before it is stored.

        Raises:
            WorkRefusedError: The work policy refuses the extraction's images.
        """
        extracted_images = ExtractedImagesTally(nb_expected_images=sum(len(page.extracted_images) for page in extract_output.pages.values()))
        stored_images: dict[Hashable, ImageContent] = {}
        page_contents: list[PageContent] = []
        for page_index in sorted(extract_output.pages.keys()):
            page = extract_output.pages[page_index]
            page_images: list[ImageContent] = []
            for extracted_image in page.extracted_images:
                source = _source_of(extracted_image=extracted_image)
                stored_image = stored_images.get(source)
                if stored_image is not None:
                    size = extracted_image.size
                    placed = {"width": size.width if size else None, "height": size.height if size else None, "caption": extracted_image.caption}
                    page_images.append(stored_image.model_copy(update=placed))
                    extracted_images.count_image()
                    continue
                extracted_images.ask_for_image()
                image_content = await self.make_image_content(
                    storage_scope=storage_scope,
                    raw_details=extracted_image,
                    extracted_images=extracted_images,
                )
                stored_images[source] = image_content
                page_images.append(image_content)
                extracted_images.count_image()
            page_contents.append(
                PageContent(
                    text_and_images=TextAndImagesContent(
                        text=TextContent(text=page.text) if page.text else None,
                        images=page_images,
                        raw_html=page.raw_html,
                    ),
                )
            )
        # A page past the inline threshold is stored, so a long document's pages travel as references: all the pages at
        # once, their writes overlapping a bounded number at a time. The dry branch never reaches here
        # (`extract_generate`), and a dry run's storage scope stores nothing anyway.
        await store_large_values(
            roots={f"page_{page_index}": page_content for page_index, page_content in enumerate(page_contents)},
            storage_provider=self.storage_provider,
            storage_scope=storage_scope,
            leaf=GENERATED_CONTENT_LEAF,
        )
        return page_contents
