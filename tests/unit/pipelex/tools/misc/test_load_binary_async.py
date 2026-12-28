import asyncio
import os
import sys
from pathlib import Path

import pytest

from pipelex.tools.misc.file_utils import load_binary_async

CONTENT = b"twelve bytes"
# Long enough for any read of a small file, and short enough for a read that waits to be seen.
_READ_SECONDS = 5


@pytest.mark.asyncio(loop_scope="class")
class TestLoadBinaryAsync:
    @pytest.mark.parametrize(
        ("nb_bytes", "expected"),
        [
            pytest.param(None, CONTENT, id="whole"),
            pytest.param(6, CONTENT[:6], id="head"),
            pytest.param(len(CONTENT) + 1, CONTENT, id="shorter_than_asked"),
        ],
    )
    async def test_a_file_is_read_whole_or_up_to_the_bytes_asked(self, tmp_path: Path, nb_bytes: int | None, expected: bytes) -> None:
        file_path = tmp_path / "note.txt"
        file_path.write_bytes(CONTENT)

        assert await load_binary_async(file_path, nb_bytes=nb_bytes) == expected

    async def test_a_link_to_a_file_is_read(self, tmp_path: Path) -> None:
        file_path = tmp_path / "note.txt"
        file_path.write_bytes(CONTENT)
        link_path = tmp_path / "link.txt"
        link_path.symlink_to(file_path)

        assert await load_binary_async(link_path) == CONTENT

    async def test_a_directory_is_not_read(self, tmp_path: Path) -> None:
        with pytest.raises(OSError, match="directory"):
            await load_binary_async(tmp_path)

    @pytest.mark.skipif(sys.platform == "win32", reason="Windows has no named pipe in its file system")
    async def test_a_named_pipe_is_refused_without_waiting_for_a_writer(self, tmp_path: Path) -> None:
        pipe_path = tmp_path / "pipe"
        os.mkfifo(pipe_path)

        with pytest.raises(OSError, match="Not a regular file"):
            await asyncio.wait_for(load_binary_async(pipe_path), timeout=_READ_SECONDS)

    @pytest.mark.skipif(sys.platform == "win32", reason="Windows has no null device in its file system")
    async def test_a_device_is_refused(self) -> None:
        with pytest.raises(OSError, match="Not a regular file"):
            await load_binary_async(Path(os.devnull))
