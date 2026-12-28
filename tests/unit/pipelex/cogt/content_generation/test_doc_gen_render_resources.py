import asyncio
import threading
from pathlib import Path
from urllib.parse import urljoin

import pytest
from mthds.method_tree.vocabulary import TreeRefusalCode
from mthds.protocol.problem.registry import CoreCode
from pytest_mock import MockerFixture

from pipelex.cogt.content_generation import doc_gen_generate
from pipelex.cogt.content_generation.doc_gen_generate import RunRenderResources
from pipelex.cogt.doc_gen.doc_gen_format import DocGenFormat, DocGenSource
from pipelex.cogt.doc_gen.document_composition import DocumentComposition
from pipelex.cogt.doc_gen.exceptions import DocGenRenderError, TemplateUrlRefusedError
from pipelex.cogt.doc_gen.layout_tree import ImageBlock, LayoutDocument
from pipelex.cogt.doc_gen.method_file_urls import RelativeUrlBase
from pipelex.cogt.doc_gen.render_job import METHOD_FILE_URL_PREFIX, LoadedResource
from pipelex.config import DOC_GEN_LIMITS_FALLBACK, fetch_max_bytes
from pipelex.core.method_trees.method_file_store import HeldFile, LocalMethodFileStore
from pipelex.errors.registry.pipelex_codes import PipelexErrorCode
from pipelex.system.caller_identity import CallerIdentity
from pipelex.system.exceptions import WorkRefusedError
from pipelex.system.work_policy import WorkMeasure, WorkPlace
from pipelex.tools.storage.in_memory_storage_provider import InMemoryStorageProvider
from pipelex.tools.storage.storage_provider_abstract import PIPELEX_STORAGE_SCHEME, CappedStoredData, StorageProviderAbstract, StoredData
from pipelex.tools.uri.exceptions import UriContentTooLargeError, UriReadRefusedError
from pipelex.tools.uri.uri_bytes import UriBytes
from tests.helpers.recorded_work_policy import amounts_asked, recorded_work_policy
from tests.unit.pipelex.providers.reportlab.reportlab_test_helpers import png_bytes

_METHOD_FILES = {
    "main.mthds": b'domain = "letters"\n',
    "templates/letter.html": b'<img src="logo.png">',
    "templates/logo.png": b"\x89PNG logo",
    "styles/print.css": b"@font-face { src: url(../fonts/brand.woff2) }",
    "fonts/brand.woff2": b"wOF2 brand",
}


def _html_document(*, url_base: RelativeUrlBase | None) -> DocumentComposition:
    return DocumentComposition(
        format=DocGenFormat.PDF, source=DocGenSource.HTML, filename="letter.pdf", title="Letter", html="<p>Letter</p>", url_base=url_base
    )


def _template_url_base(*, tree_digest: str) -> RelativeUrlBase:
    return RelativeUrlBase(tree_digest=tree_digest, holder="templates/letter.html", template_label="the template file 'templates/letter.html'")


@pytest.mark.asyncio(loop_scope="class")
class TestRunRenderResources:
    @pytest.fixture
    def method_store(self, mocker: MockerFixture) -> LocalMethodFileStore:
        """A method file store of the test's own, as the one the print reads method files through."""
        store = LocalMethodFileStore()
        mocker.patch("pipelex.core.method_trees.method_files.get_method_file_store", return_value=store)
        return store

    async def test_a_url_joined_to_the_base_reads_the_method_file_through_the_store(
        self, mocker: MockerFixture, method_store: LocalMethodFileStore
    ) -> None:
        """The image beside the template, a stylesheet and the font it names are read from the tree, the listing once."""
        tree = method_store.hold_files(holder="library", files={path: HeldFile.of_bytes(data=data) for path, data in _METHOD_FILES.items()})
        url_base = _template_url_base(tree_digest=tree.digest)
        listing_spy = mocker.spy(method_store, "read_tree_listing")
        loader = mocker.patch.object(doc_gen_generate, "load_bytes_and_mime_type_from_any_uri", new_callable=mocker.AsyncMock)
        resources = RunRenderResources(
            storage_provider=mocker.MagicMock(spec=StorageProviderAbstract),
            read_scope="org/acme",
            loop=asyncio.get_running_loop(),
            document=_html_document(url_base=url_base),
        )
        logo_url = urljoin(url_base.base_url, "logo.png")
        stylesheet_url = urljoin(url_base.base_url, "../styles/print.css")
        font_url = urljoin(stylesheet_url, "../fonts/brand.woff2")

        loaded = [await asyncio.to_thread(resources.load, uri=url, position="a file of the document") for url in (logo_url, stylesheet_url, font_url)]

        assert loaded == [
            LoadedResource(data=_METHOD_FILES["templates/logo.png"], mime_type=None),
            LoadedResource(data=_METHOD_FILES["styles/print.css"], mime_type=None),
            LoadedResource(data=_METHOD_FILES["fonts/brand.woff2"], mime_type=None),
        ]
        listing_spy.assert_called_once_with(tree_digest=tree.digest, read_scope="org/acme")
        loader.assert_not_awaited()

    async def test_a_relative_url_handed_as_written_resolves_against_the_template(
        self, mocker: MockerFixture, method_store: LocalMethodFileStore
    ) -> None:
        tree = method_store.hold_files(holder="library", files={path: HeldFile.of_bytes(data=data) for path, data in _METHOD_FILES.items()})
        resources = RunRenderResources(
            storage_provider=mocker.MagicMock(spec=StorageProviderAbstract),
            read_scope=None,
            loop=asyncio.get_running_loop(),
            document=_html_document(url_base=_template_url_base(tree_digest=tree.digest)),
        )

        loaded = await asyncio.to_thread(resources.load, uri="../fonts/brand.woff2", position="font 1 of the document")

        assert loaded == LoadedResource(data=_METHOD_FILES["fonts/brand.woff2"], mime_type=None)

    @pytest.mark.parametrize(
        ("written", "code", "named"),
        [
            pytest.param("../../secret.txt", TreeRefusalCode.REFERENCE_LEAVES_TREE, "climbs above the root", id="climbs_above_the_root"),
            pytest.param("/etc/passwd", TreeRefusalCode.REFERENCE_LEAVES_TREE, "starts with '/'", id="root_relative"),
            pytest.param("missing.png", TreeRefusalCode.REFERENCE_NOT_IN_TREE, "'templates/missing.png', which is not a file", id="absent"),
        ],
    )
    async def test_a_url_naming_no_file_of_the_tree_is_refused_and_nothing_else_is_read(
        self, mocker: MockerFixture, method_store: LocalMethodFileStore, written: str, code: TreeRefusalCode, named: str
    ) -> None:
        tree = method_store.hold_files(holder="library", files={path: HeldFile.of_bytes(data=data) for path, data in _METHOD_FILES.items()})
        url_base = _template_url_base(tree_digest=tree.digest)
        loader = mocker.patch.object(doc_gen_generate, "load_bytes_and_mime_type_from_any_uri", new_callable=mocker.AsyncMock)
        blob_spy = mocker.spy(method_store, "read_blob")
        resources = RunRenderResources(
            storage_provider=mocker.MagicMock(spec=StorageProviderAbstract),
            read_scope=None,
            loop=asyncio.get_running_loop(),
            document=_html_document(url_base=url_base),
        )

        with pytest.raises(TemplateUrlRefusedError) as exc_info:
            await asyncio.to_thread(resources.load, uri=urljoin(url_base.base_url, written), position="image 1 of the document")

        assert exc_info.value.refusal_code == code
        assert exc_info.value.message.startswith("Refused to read image 1 of the document.")
        assert named in exc_info.value.message
        assert "the template file 'templates/letter.html'" in exc_info.value.message
        loader.assert_not_awaited()
        blob_spy.assert_not_called()

    @pytest.mark.parametrize(
        ("written", "tree_path"),
        [
            pytest.param("../main.mthds", "main.mthds", id="bundle"),
            pytest.param("letter.html", "templates/letter.html", id="template"),
        ],
    )
    async def test_a_file_of_the_tree_that_is_no_asset_is_refused_unread(
        self, mocker: MockerFixture, method_store: LocalMethodFileStore, written: str, tree_path: str
    ) -> None:
        """A URL a run's input supplies may name any file of the method: only an image, a stylesheet or a font is read."""
        tree = method_store.hold_files(holder="library", files={path: HeldFile.of_bytes(data=data) for path, data in _METHOD_FILES.items()})
        url_base = _template_url_base(tree_digest=tree.digest)
        blob_spy = mocker.spy(method_store, "read_blob")
        resources = RunRenderResources(
            storage_provider=mocker.MagicMock(spec=StorageProviderAbstract),
            read_scope=None,
            loop=asyncio.get_running_loop(),
            document=_html_document(url_base=url_base),
        )

        for uri in (urljoin(url_base.base_url, written), written):
            with pytest.raises(TemplateUrlRefusedError) as exc_info:
                await asyncio.to_thread(resources.load, uri=uri, position="attachment 1 of the document")
            assert exc_info.value.refusal_code is None
            assert f"'{tree_path}', which is not an image, a stylesheet or a font" in exc_info.value.message
        blob_spy.assert_not_called()

    async def test_a_root_absolute_local_path_in_an_html_print_is_read_as_a_local_path(self, mocker: MockerFixture, tmp_path: Path) -> None:
        """An absolute path is no relative URL: an unscoped run reads it from its disk, as before, and a scoped run refuses it."""
        photo_path = tmp_path / "photo.png"
        photo_path.write_bytes(b"\x89PNG local")
        storage_provider = mocker.MagicMock(spec=StorageProviderAbstract)
        unscoped = RunRenderResources(
            storage_provider=storage_provider, read_scope=None, loop=asyncio.get_running_loop(), document=_html_document(url_base=None)
        )
        scoped = RunRenderResources(
            storage_provider=storage_provider, read_scope="org/acme", loop=asyncio.get_running_loop(), document=_html_document(url_base=None)
        )

        loaded = await asyncio.to_thread(unscoped.load, uri=str(photo_path), position="image 1 of the document")

        assert loaded.data == b"\x89PNG local"
        with pytest.raises(UriReadRefusedError) as exc_info:
            await asyncio.to_thread(scoped.load, uri=str(photo_path), position="image 1 of the document")
        assert exc_info.value.resolve_error_code() == CoreCode.SECURITY_METHOD_URL_REFUSED

    async def test_a_method_file_url_in_a_document_with_no_html_is_refused_for_its_source(self, mocker: MockerFixture) -> None:
        loader = mocker.patch.object(doc_gen_generate, "load_bytes_and_mime_type_from_any_uri", new_callable=mocker.AsyncMock)
        layout_document = DocumentComposition(
            format=DocGenFormat.PDF,
            source=DocGenSource.LAYOUT,
            filename="letter.pdf",
            title="Letter",
            layout=LayoutDocument(title="Letter", blocks=[]),
        )
        resources = RunRenderResources(
            storage_provider=mocker.MagicMock(spec=StorageProviderAbstract),
            read_scope=None,
            loop=asyncio.get_running_loop(),
            document=layout_document,
        )

        with pytest.raises(TemplateUrlRefusedError) as exc_info:
            await asyncio.to_thread(resources.load, uri=f"{METHOD_FILE_URL_PREFIX}{'ab' * 32}/logo.png", position="image 1 of the document")

        assert "this document is printed from the auto-layout of its inputs" in exc_info.value.message
        assert "inline template" not in exc_info.value.message
        loader.assert_not_awaited()

    async def test_a_relative_url_of_html_with_no_method_tree_is_refused_and_never_read_from_disk(self, mocker: MockerFixture) -> None:
        """A template that belongs to no method tree names no file by a relative URL, so no local path is ever opened."""
        loader = mocker.patch.object(doc_gen_generate, "load_bytes_and_mime_type_from_any_uri", new_callable=mocker.AsyncMock)
        resources = RunRenderResources(
            storage_provider=mocker.MagicMock(spec=StorageProviderAbstract),
            read_scope=None,
            loop=asyncio.get_running_loop(),
            document=_html_document(url_base=None),
        )

        for uri in ("logo.png", "../../etc/passwd", f"{METHOD_FILE_URL_PREFIX}{'ab' * 32}/logo.png"):
            with pytest.raises(TemplateUrlRefusedError) as exc_info:
                await asyncio.to_thread(resources.load, uri=uri, position="image 1 of the document")
            assert exc_info.value.refusal_code is None
            assert "belongs to no method's folder" in exc_info.value.message
        loader.assert_not_awaited()

    async def test_a_url_with_a_scheme_in_an_html_print_is_read_as_it_names(self, mocker: MockerFixture, method_store: LocalMethodFileStore) -> None:
        tree = method_store.hold_files(holder="library", files={path: HeldFile.of_bytes(data=data) for path, data in _METHOD_FILES.items()})
        loader = mocker.patch.object(
            doc_gen_generate,
            "load_bytes_and_mime_type_from_any_uri",
            new_callable=mocker.AsyncMock,
            return_value=UriBytes(data=b"\x89PNG remote", mime_type="image/png"),
        )
        listing_spy = mocker.spy(method_store, "read_tree_listing")
        resources = RunRenderResources(
            storage_provider=mocker.MagicMock(spec=StorageProviderAbstract),
            read_scope=None,
            loop=asyncio.get_running_loop(),
            document=_html_document(url_base=_template_url_base(tree_digest=tree.digest)),
        )

        loaded = await asyncio.to_thread(resources.load, uri="https://cdn.example.com/logo.png", position="image 1 of the document")

        assert loaded == LoadedResource(data=b"\x89PNG remote", mime_type="image/png")
        loader.assert_awaited_once()
        listing_spy.assert_not_called()

    async def test_a_print_with_no_html_reads_a_local_path_as_it_did(self, mocker: MockerFixture) -> None:
        """A layout's image is a URI the step's data gave, never a file of a method tree, so a local path keeps its arm."""
        loader = mocker.patch.object(
            doc_gen_generate,
            "load_bytes_and_mime_type_from_any_uri",
            new_callable=mocker.AsyncMock,
            return_value=UriBytes(data=b"\x89PNG local", mime_type=None),
        )
        layout_document = DocumentComposition(
            format=DocGenFormat.PDF,
            source=DocGenSource.LAYOUT,
            filename="letter.pdf",
            title="Letter",
            layout=LayoutDocument(title="Letter", blocks=[]),
        )
        resources = RunRenderResources(
            storage_provider=mocker.MagicMock(spec=StorageProviderAbstract),
            read_scope=None,
            loop=asyncio.get_running_loop(),
            document=layout_document,
        )

        loaded = await asyncio.to_thread(resources.load, uri="images/photo.png", position="image 1 of the document")

        assert loaded == LoadedResource(data=b"\x89PNG local", mime_type=None)
        loader.assert_awaited_once()

    async def test_a_read_returns_the_bytes_with_the_type_the_source_gives(self, mocker: MockerFixture) -> None:
        """An engine reading from its worker thread gets the file's bytes and the media type its source gave them."""
        storage_uri = f"{PIPELEX_STORAGE_SCHEME}scope/assets/theme"
        storage_provider = mocker.MagicMock(spec=StorageProviderAbstract)
        storage_provider.load_with_metadata_capped = mocker.AsyncMock(
            return_value=CappedStoredData(stored=StoredData(data=b"body {}", mime_type="text/css; charset=utf-8"), size=7)
        )
        resources = RunRenderResources(storage_provider=storage_provider, read_scope=None, loop=asyncio.get_running_loop())

        loaded = await asyncio.to_thread(resources.load, uri=storage_uri, position="stylesheet 1 of the document")

        assert loaded == LoadedResource(data=b"body {}", mime_type="text/css")

    async def test_a_remote_read_whose_source_gives_no_type_returns_none(self, mocker: MockerFixture) -> None:
        mocker.patch.object(
            doc_gen_generate,
            "load_bytes_and_mime_type_from_any_uri",
            new_callable=mocker.AsyncMock,
            return_value=UriBytes(data=b"\x89PNG", mime_type=None),
        )
        resources = RunRenderResources(
            storage_provider=mocker.MagicMock(spec=StorageProviderAbstract), read_scope=None, loop=asyncio.get_running_loop()
        )

        loaded = await asyncio.to_thread(resources.load, uri="https://example.com/photo", position="image 1 of the document")

        assert loaded == LoadedResource(data=b"\x89PNG", mime_type=None)

    async def test_a_stored_file_past_the_fetch_cap_is_refused(self, mocker: MockerFixture) -> None:
        """A file an engine asks for from its thread is held to the cap of the images read before the print."""
        mocker.patch.object(doc_gen_generate, "fetch_max_bytes", return_value=10)
        storage_provider = InMemoryStorageProvider({"scope/assets/theme.css": b"body { color: navy; }"})
        resources = RunRenderResources(storage_provider=storage_provider, read_scope=None, loop=asyncio.get_running_loop())

        with pytest.raises(UriContentTooLargeError):
            await asyncio.to_thread(resources.load, uri=f"{PIPELEX_STORAGE_SCHEME}scope/assets/theme.css", position="stylesheet 1 of the document")

    async def test_a_read_outside_the_scope_is_refused_before_loading(self, mocker: MockerFixture) -> None:
        loader = mocker.patch.object(doc_gen_generate, "load_bytes_and_mime_type_from_any_uri", new_callable=mocker.AsyncMock)
        resources = RunRenderResources(
            storage_provider=mocker.MagicMock(spec=StorageProviderAbstract), read_scope="scope-a", loop=asyncio.get_running_loop()
        )

        with pytest.raises(UriReadRefusedError):
            await asyncio.to_thread(resources.load, uri=f"{PIPELEX_STORAGE_SCHEME}scope-b/assets/theme.css", position="stylesheet 1 of the document")

        loader.assert_not_awaited()

    async def test_a_read_that_times_out_is_a_render_error_and_is_cancelled(self, mocker: MockerFixture) -> None:
        """A slow read fails the print with a `DocGenRenderError` naming its position, and stops running on the loop."""
        was_cancelled = asyncio.Event()

        async def _never_answers(uri: str, *, storage_provider: StorageProviderAbstract, max_bytes: int | None) -> UriBytes:  # ruff: ignore[unused-function-argument]
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                was_cancelled.set()
                raise
            return UriBytes(data=b"")

        mocker.patch.object(doc_gen_generate, "_RESOURCE_LOAD_TIMEOUT_SECONDS", 0.05)
        mocker.patch.object(doc_gen_generate, "load_bytes_and_mime_type_from_any_uri", _never_answers)
        resources = RunRenderResources(
            storage_provider=mocker.MagicMock(spec=StorageProviderAbstract), read_scope=None, loop=asyncio.get_running_loop()
        )

        with pytest.raises(DocGenRenderError, match="image 1 of the document"):
            await asyncio.to_thread(resources.load, uri="https://example.com/photo.png", position="image 1 of the document")
        await asyncio.wait_for(was_cancelled.wait(), timeout=5)

    async def test_the_images_of_a_layout_are_read_on_the_loop_once_each_and_served_to_the_engine(self, mocker: MockerFixture) -> None:
        """An image printed twice is read once, before the print takes its thread, and the engine's read returns it."""
        loader = mocker.patch.object(
            doc_gen_generate, "load_bytes_and_mime_type_from_any_uri", new_callable=mocker.AsyncMock, return_value=UriBytes(data=b"\x89PNG chart")
        )
        layout = LayoutDocument(
            title="Report",
            blocks=[ImageBlock(url="https://example.com/chart.png"), ImageBlock(url="https://example.com/chart.png", caption="Again")],
        )
        resources = RunRenderResources(
            storage_provider=mocker.MagicMock(spec=StorageProviderAbstract), read_scope=None, loop=asyncio.get_running_loop()
        )

        await resources.preload_images(layout=layout)
        loaded = await asyncio.to_thread(resources.load, uri="https://example.com/chart.png", position="image 2 of the document")

        assert loaded.data == b"\x89PNG chart"
        loader.assert_awaited_once()

    async def test_an_engine_is_handed_a_jpeg_with_its_first_exif_alone(self, mocker: MockerFixture) -> None:
        exif = b"\xff\xe1\x00\x0aExif\0\0MM"
        mocker.patch.object(
            doc_gen_generate,
            "load_bytes_and_mime_type_from_any_uri",
            new_callable=mocker.AsyncMock,
            return_value=UriBytes(data=b"\xff\xd8" + exif * 3 + b"\xff\xd9", mime_type="image/jpeg"),
        )
        resources = RunRenderResources(
            storage_provider=mocker.MagicMock(spec=StorageProviderAbstract), read_scope=None, loop=asyncio.get_running_loop()
        )

        await resources.preload_images(layout=LayoutDocument(title="Report", blocks=[ImageBlock(url="https://example.com/photo.jpg")]))
        loaded = await asyncio.to_thread(resources.load, uri="https://example.com/photo.jpg", position="image 1 of the document")

        assert loaded == LoadedResource(data=b"\xff\xd8" + exif + b"\xff\xd9", mime_type="image/jpeg")

    async def test_the_reads_of_a_print_end_at_its_deadline_even_when_each_read_is_within_its_own_limit(self, mocker: MockerFixture) -> None:
        """Images that each arrive within the per-read limit still fail the print once their reads pass the print's limit."""

        async def _slow_answer(uri: str, *, storage_provider: StorageProviderAbstract, max_bytes: int | None) -> UriBytes:  # ruff: ignore[unused-function-argument]
            await asyncio.sleep(0.06)
            return UriBytes(data=b"\x89PNG photo")

        mocker.patch.object(doc_gen_generate, "load_bytes_and_mime_type_from_any_uri", _slow_answer)
        layout = LayoutDocument(title="Album", blocks=[ImageBlock(url=f"https://example.com/photo-{index}.png") for index in range(10)])
        resources = RunRenderResources(
            storage_provider=mocker.MagicMock(spec=StorageProviderAbstract),
            read_scope=None,
            loop=asyncio.get_running_loop(),
            reads_timeout_seconds=0.15,
        )

        with pytest.raises(DocGenRenderError, match="the reads of a print may take") as exc_info:
            await resources.preload_images(layout=layout)

        assert exc_info.value.resolve_error_code() == PipelexErrorCode.DOCGEN_PRINT_TIMEOUT
        assert exc_info.value.given_params == {"limit": 0.15}

    async def test_reading_the_header_of_an_image_ends_with_the_reads_of_the_print(self, mocker: MockerFixture) -> None:
        """The threads that read headers may all be busy, which holds up a print no longer than its reads may take."""
        released = threading.Event()

        def _wait_for_the_release(*, data: bytes, position: str) -> None:  # ruff: ignore[unused-function-argument]
            released.wait(5)

        mocker.patch.object(
            doc_gen_generate, "load_bytes_and_mime_type_from_any_uri", new_callable=mocker.AsyncMock, return_value=UriBytes(data=b"\x89PNG photo")
        )
        mocker.patch.object(doc_gen_generate, "declared_image_size", _wait_for_the_release)
        resources = RunRenderResources(
            storage_provider=mocker.MagicMock(spec=StorageProviderAbstract),
            read_scope=None,
            loop=asyncio.get_running_loop(),
            reads_timeout_seconds=0.05,
        )

        try:
            with pytest.raises(DocGenRenderError, match="the reads of a print may take") as exc_info:
                await resources.preload_images(layout=LayoutDocument(title="Album", blocks=[ImageBlock(url="https://example.com/photo.png")]))
        finally:
            released.set()

        assert exc_info.value.resolve_error_code() == PipelexErrorCode.DOCGEN_PRINT_TIMEOUT

    async def test_an_engine_read_after_the_deadline_is_refused_without_reading(self, mocker: MockerFixture) -> None:
        loader = mocker.patch.object(doc_gen_generate, "load_bytes_and_mime_type_from_any_uri", new_callable=mocker.AsyncMock)
        resources = RunRenderResources(
            storage_provider=mocker.MagicMock(spec=StorageProviderAbstract),
            read_scope=None,
            loop=asyncio.get_running_loop(),
            reads_timeout_seconds=0.01,
        )
        await asyncio.sleep(0.02)

        with pytest.raises(DocGenRenderError, match="stylesheet 1 of the document"):
            await asyncio.to_thread(resources.load, uri="https://example.com/print.css", position="stylesheet 1 of the document")

        loader.assert_not_awaited()

    async def test_an_image_past_the_pixel_limits_stops_the_reads_still_to_come(self, mocker: MockerFixture) -> None:
        """The first image's header is checked as it is read, so the images after it are never read."""
        mocker.patch.object(doc_gen_generate, "doc_gen_limits", return_value=DOC_GEN_LIMITS_FALLBACK.model_copy(update={"max_image_pixels": 1000}))
        loader = mocker.patch.object(
            doc_gen_generate,
            "load_bytes_and_mime_type_from_any_uri",
            new_callable=mocker.AsyncMock,
            return_value=UriBytes(data=png_bytes(width=100, height=100)),
        )
        layout = LayoutDocument(title="Album", blocks=[ImageBlock(url=f"https://example.com/photo-{index}.png") for index in range(5)])
        resources = RunRenderResources(
            storage_provider=mocker.MagicMock(spec=StorageProviderAbstract), read_scope=None, loop=asyncio.get_running_loop()
        )

        with pytest.raises(DocGenRenderError, match="100 by 100 pixels") as exc_info:
            await resources.preload_images(layout=layout)

        assert exc_info.value.given_params == {"reason": "image_too_large", "element": "image 1 of the document"}
        loader.assert_awaited_once()
        assert loader.await_args is not None
        assert loader.await_args.kwargs["max_bytes"] == fetch_max_bytes()

    async def test_a_missing_local_image_fails_the_print_as_unreadable(self, mocker: MockerFixture, tmp_path: Path) -> None:
        layout = LayoutDocument(title="Report", blocks=[ImageBlock(url=str(tmp_path / "missing.png"))])
        resources = RunRenderResources(
            storage_provider=mocker.MagicMock(spec=StorageProviderAbstract), read_scope=None, loop=asyncio.get_running_loop()
        )

        with pytest.raises(DocGenRenderError, match="image 1 of the document") as exc_info:
            await resources.preload_images(layout=layout)

        assert exc_info.value.resolve_error_code() == PipelexErrorCode.DOCGEN_CONTENT_UNPRINTABLE
        assert exc_info.value.given_params == {"reason": "image_unreadable", "element": "image 1 of the document"}

    async def test_a_read_past_its_own_limit_reports_that_limit(self, mocker: MockerFixture) -> None:
        mocker.patch.object(doc_gen_generate, "_RESOURCE_LOAD_TIMEOUT_SECONDS", 0.05)

        async def _slow_answer(uri: str, *, storage_provider: StorageProviderAbstract, max_bytes: int | None) -> UriBytes:  # ruff: ignore[unused-function-argument]
            await asyncio.sleep(1)
            return UriBytes(data=b"\x89PNG photo")

        mocker.patch.object(doc_gen_generate, "load_bytes_and_mime_type_from_any_uri", _slow_answer)
        layout = LayoutDocument(title="Album", blocks=[ImageBlock(url="https://example.com/photo.png")])
        resources = RunRenderResources(
            storage_provider=mocker.MagicMock(spec=StorageProviderAbstract),
            read_scope=None,
            loop=asyncio.get_running_loop(),
            reads_timeout_seconds=30,
        )

        with pytest.raises(DocGenRenderError, match="one read may take") as exc_info:
            await resources.preload_images(layout=layout)

        assert exc_info.value.given_params == {"limit": 0.05}

    async def test_the_work_policy_is_asked_about_the_files_of_the_layout_and_of_the_engine_together(self, mocker: MockerFixture) -> None:
        """The engine reads from a thread of its own, and the policy is still told whom the print is for."""
        chart = png_bytes(width=20, height=10)
        mocker.patch.object(
            doc_gen_generate, "load_bytes_and_mime_type_from_any_uri", new_callable=mocker.AsyncMock, return_value=UriBytes(data=chart)
        )
        caller_identity = CallerIdentity(user_id="alice")
        resources = RunRenderResources(
            storage_provider=mocker.MagicMock(spec=StorageProviderAbstract),
            read_scope=None,
            loop=asyncio.get_running_loop(),
            caller_identity=caller_identity,
        )
        layout = LayoutDocument(title="Report", blocks=[ImageBlock(url="https://example.com/1.png"), ImageBlock(url="https://example.com/1.png")])

        with recorded_work_policy(limits={(WorkPlace.PRINT_FILES, WorkMeasure.BYTES): 2 * len(chart)}) as requests:
            await resources.preload_images(layout=layout)
            await asyncio.get_running_loop().run_in_executor(None, lambda: resources.load(uri="https://example.com/2.png", position="image 2"))
            with pytest.raises(WorkRefusedError):
                await asyncio.to_thread(resources.load, uri="https://example.com/3.png", position="image 3")

        assert amounts_asked(requests=requests, place=WorkPlace.PRINT_FILES, measure=WorkMeasure.ITEMS) == [1, 1, 2, 2, 3, 3]
        assert amounts_asked(requests=requests, place=WorkPlace.PRINT_FILES, measure=WorkMeasure.BYTES) == [
            total * len(chart) for total in (0, 1, 1, 2, 2, 3)
        ]
        assert all(request.caller_identity == caller_identity for request in requests)
