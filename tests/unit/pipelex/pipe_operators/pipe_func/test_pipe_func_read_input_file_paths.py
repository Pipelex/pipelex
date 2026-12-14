import json
from pathlib import Path

import pytest

from pipelex.pipe_operators.func.exceptions import PipeFuncExecutionError
from pipelex.pipe_operators.func.pipe_func_input_files import (
    INPUT_FILES_MANIFEST_NAME,
    PipeFuncInputFile,
    PipeFuncInputFilesManifest,
    read_input_file_paths,
    write_input_files_manifest,
)
from pipelex.system.entry_file_reads import entry_file_url_digest
from pipelex.tools.storage.in_memory_storage_provider import InMemoryStorageProvider
from tests.unit.pipelex.pipe_operators.pipe_func.input_files_helpers import file_to_read, stored_document, write_files


class TestReadInputFilePaths:
    @pytest.mark.asyncio
    async def test_the_manifest_gives_each_file_by_the_digest_of_its_url(self, tmp_path: Path) -> None:
        storage = InMemoryStorageProvider()
        report = stored_document(storage=storage, key="org_abc/uploads/report.pdf", data=b"report")
        manifest = await write_files(files_to_read=[file_to_read(report)], directory=tmp_path, storage=storage)
        await write_input_files_manifest(manifest=manifest, directory=tmp_path)

        paths = read_input_file_paths(directory=tmp_path)

        assert {digest: path.read_bytes() for digest, path in paths.items()} == {entry_file_url_digest(url=report.url): b"report"}
        assert json.loads((tmp_path / INPUT_FILES_MANIFEST_NAME).read_text(encoding="utf-8")) == {
            "files": [{"url_digest": entry_file_url_digest(url=report.url), "path": "1/report.pdf", "size": 6}]
        }

    @pytest.mark.parametrize("kind", ["climbing", "absolute", "link", "missing", "directory", "null_byte"])
    def test_an_entry_that_leaves_the_directory_is_refused(self, tmp_path: Path, kind: str) -> None:
        directory = tmp_path / "files"
        (directory / "1").mkdir(parents=True)
        outside = tmp_path / "outside.txt"
        outside.write_bytes(b"outside")
        (directory / "1" / "link.txt").symlink_to(outside)
        entry_path = {
            "climbing": "../outside.txt",
            "absolute": str(outside),
            "link": "1/link.txt",
            "missing": "1/missing.txt",
            "directory": "1",
            "null_byte": "1/a\x00b",
        }[kind]
        manifest = PipeFuncInputFilesManifest(files=[PipeFuncInputFile(url_digest="abc", path=entry_path, size=7)])
        (directory / INPUT_FILES_MANIFEST_NAME).write_text(manifest.model_dump_json(), encoding="utf-8")

        with pytest.raises(PipeFuncExecutionError) as exc_info:
            read_input_file_paths(directory=directory)

        assert str(tmp_path) not in str(exc_info.value)

    @pytest.mark.parametrize("manifest_text", [None, "not json", '{"files": [{"path": 3}]}'], ids=["absent", "not_json", "another_shape"])
    def test_a_directory_without_a_manifest_that_reads_is_refused(self, tmp_path: Path, manifest_text: str | None) -> None:
        if manifest_text is not None:
            (tmp_path / INPUT_FILES_MANIFEST_NAME).write_text(manifest_text, encoding="utf-8")

        with pytest.raises(PipeFuncExecutionError, match=r"manifest\.json") as exc_info:
            read_input_file_paths(directory=tmp_path)

        assert str(tmp_path) not in str(exc_info.value)
