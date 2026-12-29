"""In a validation's dry run, the text at an address is a stand-in, which the text loaders answer."""

from __future__ import annotations

import base64
from typing import TYPE_CHECKING, Any

import pytest

from pipelex.base_exceptions import PipelexUnexpectedError
from pipelex.core.stuffs.text_content import TextContent
from pipelex.system.read_stand_ins import ReadStandIns, scoped_read_stand_ins
from pipelex.tools.misc.file_fetch_utils import fetch_file_from_url_httpx
from pipelex.tools.misc.file_utils import load_binary_async
from pipelex.tools.storage.in_memory_storage_provider import InMemoryStorageProvider
from pipelex.tools.tabular.table_reader import list_content_from_table_file
from pipelex.tools.uri.uri_bytes import load_bytes_from_any_uri
from pipelex.tools.uri.uri_read_scope import UriReference, authorize_uri_read
from pipelex.tools.uri.uri_text import load_text_from_any_uri, load_text_under_limit, load_texts_from_any_uris

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine
    from pathlib import Path

KEY = "org_abc/assets/note.txt"
STORED_URL = f"pipelex-storage://{KEY}"
NOTE = "The note as written."
STAND_INS = ReadStandIns(text="a stand-in", json_text='{"a": "stand-in"}')
DATA_URL = f"data:text/plain;base64,{base64.b64encode(NOTE.encode('utf-8')).decode('ascii')}"


def _storage() -> InMemoryStorageProvider:
    storage = InMemoryStorageProvider()
    storage.root[KEY] = NOTE.encode("utf-8")
    return storage


@pytest.mark.asyncio(loop_scope="class")
class TestUriTextStandIns:
    @pytest.mark.parametrize(
        "uri",
        [
            STORED_URL,
            "pipelex-storage://org_xyz/assets/note.txt",
            "pipelex-storage://org_abc/no/such/note.txt",
            "notes/note.txt",
            "https://example.com/n",
        ],
    )
    async def test_every_address_gives_the_stand_in(self, uri: str) -> None:
        storage = _storage()
        with scoped_read_stand_ins(read_stand_ins=STAND_INS):
            text = await load_text_from_any_uri(uri, read_scope="org_abc", position="a text", storage_provider=storage)
            json_text = await load_text_from_any_uri(uri, read_scope="org_abc", position="a value", storage_provider=storage, is_json=True)
            under_limit = await load_text_under_limit(uri=uri, read_scope="org_abc", position="a text", max_bytes=1000, storage_provider=storage)
        assert text == STAND_INS.text
        assert json_text == STAND_INS.json_text
        assert under_limit.text == STAND_INS.text
        assert under_limit.size == len(STAND_INS.text)

    async def test_a_stand_in_past_the_caller_s_limit_is_not_handed_over(self) -> None:
        with scoped_read_stand_ins(read_stand_ins=STAND_INS):
            under_limit = await load_text_under_limit(uri=STORED_URL, read_scope="org_abc", position="a text", max_bytes=3)
        assert under_limit.text is None
        assert under_limit.size > 3

    async def test_several_references_each_get_the_stand_in_of_their_kind(self) -> None:
        references = [UriReference(uri=STORED_URL, position="a text"), UriReference(uri=STORED_URL, position="a value", json_tree_count=1)]
        with scoped_read_stand_ins(read_stand_ins=STAND_INS):
            texts = await load_texts_from_any_uris(uri_references=references, read_scope="org_abc", storage_provider=_storage())
        assert texts == [STAND_INS.text, STAND_INS.json_text]

    async def test_a_data_url_keeps_its_own_text(self) -> None:
        with scoped_read_stand_ins(read_stand_ins=STAND_INS):
            assert await load_text_from_any_uri(DATA_URL, read_scope="org_abc", position="a text") == NOTE

    async def test_the_text_itself_is_read_once_the_validation_is_over(self) -> None:
        with scoped_read_stand_ins(read_stand_ins=STAND_INS):
            pass
        assert await load_text_from_any_uri(STORED_URL, read_scope="org_abc", position="a text", storage_provider=_storage()) == NOTE

    async def test_an_address_with_a_stand_in_needs_no_read_scope(self) -> None:
        with scoped_read_stand_ins(read_stand_ins=STAND_INS):
            authorize_uri_read(uri="pipelex-storage://org_xyz/assets/photo.png", read_scope="org_abc", position="an image")

    async def test_every_reader_below_the_loaders_raises(self, tmp_path: Path) -> None:
        note_path = tmp_path / "note.txt"
        note_path.write_text(NOTE)
        storage = _storage()
        reads: list[Callable[[], Coroutine[Any, Any, object]]] = [
            lambda: load_bytes_from_any_uri(STORED_URL, storage_provider=storage),
            lambda: load_bytes_from_any_uri(str(note_path)),
            lambda: load_binary_async(note_path),
            lambda: fetch_file_from_url_httpx("https://example.com/note.txt"),
            lambda: storage.load(STORED_URL),
            lambda: storage.load_with_metadata(STORED_URL),
            lambda: storage.load_with_metadata_capped(STORED_URL, max_bytes=1000),
            lambda: storage.load_head(STORED_URL, nb_bytes=10),
            lambda: storage.load_head_with_metadata(STORED_URL, nb_bytes=10),
            lambda: storage.load_size(STORED_URL),
            lambda: storage.load_metadata(STORED_URL),
        ]
        for read in reads:
            with scoped_read_stand_ins(read_stand_ins=STAND_INS), pytest.raises(PipelexUnexpectedError, match="stand-in"):
                await read()
        for table_name in ("notes.csv", "notes.xlsx"):
            with scoped_read_stand_ins(read_stand_ins=STAND_INS), pytest.raises(PipelexUnexpectedError, match="stand-in"):
                list_content_from_table_file(path=tmp_path / table_name, row_model=TextContent, input_name="notes")
        assert await load_bytes_from_any_uri(str(note_path)) == NOTE.encode("utf-8")
