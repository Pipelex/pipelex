import asyncio
import base64
import json
import tempfile
from pathlib import Path
from typing import Any

import pytest
from mthds.protocol.problem.registry import CoreCode
from pytest_mock import MockerFixture

from pipelex.core.concepts.concept_factory import ConceptFactory
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.memory.working_memory import WorkingMemory
from pipelex.core.memory.working_memory_factory import WorkingMemoryFactory
from pipelex.core.stuffs.audio_content import AudioContent
from pipelex.core.stuffs.document_content import DocumentContent
from pipelex.core.stuffs.file_content import FileContent
from pipelex.core.stuffs.image_content import ImageContent
from pipelex.core.stuffs.list_content import ListContent
from pipelex.core.stuffs.stuff import Stuff
from pipelex.core.stuffs.stuff_content import StuffContent
from pipelex.core.stuffs.stuff_factory import StuffFactory
from pipelex.errors.problem import PipelexProblem, ProblemView
from pipelex.pipe_operators.func.exceptions import PipeFuncExecutionError, PipeFuncInputFileError
from pipelex.pipe_operators.func.pipe_func_input_files import (
    INPUT_FILES_MANIFEST_NAME,
    InputFileToRead,
    PipeFuncInputFile,
    PipeFuncInputFilesManifest,
    find_input_files,
    local_file_name,
    memory_with_input_files,
    read_input_file_paths,
    write_input_files,
    write_input_files_manifest,
)
from pipelex.system.entry_file_reads import entry_file_url_digest
from pipelex.tools.misc.exceptions import RemoteFileFetchError
from pipelex.tools.network.exceptions import SsrfBlockedError
from pipelex.tools.storage.in_memory_storage_provider import InMemoryStorageProvider
from pipelex.tools.uri.exceptions import UriReadRefusedError

READ_SCOPE = "org_abc"
STORAGE_URI_SCHEME = "pipelex-storage://"
FETCH_TARGET = "pipelex.tools.uri.uri_bytes.fetch_file_and_content_type_from_url_httpx"
XLSX_MIME_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PNG_HEAD = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"


def _to_read(content: FileContent, *, field: str = "report") -> InputFileToRead:
    return InputFileToRead(content=content, input_name=field.split("[", maxsplit=1)[0], field=field)


def _params(problem: PipelexProblem) -> dict[str, Any]:
    return problem.params.model_dump(exclude_none=True) if problem.params else {}


def _stored(*, storage: InMemoryStorageProvider, key: str, data: bytes) -> DocumentContent:
    storage.root[key] = data
    return DocumentContent(url=f"{STORAGE_URI_SCHEME}{key}")


def _stuff(*, name: str, content: StuffContent) -> Stuff:
    return StuffFactory.make_stuff(
        concept=ConceptFactory.make_native_concept(native_concept_code=NativeConceptCode.DOCUMENT), content=content, name=name
    )


def _memory(**contents: StuffContent) -> WorkingMemory:
    return WorkingMemoryFactory.make_from_multiple_stuffs([_stuff(name=name, content=content) for name, content in contents.items()])


async def _write(
    *,
    files_to_read: list[InputFileToRead],
    directory: Path,
    storage: InMemoryStorageProvider | None = None,
    read_scope: str | None = READ_SCOPE,
    max_file_bytes: int = 1000,
    max_total_bytes: int | None = None,
) -> PipeFuncInputFilesManifest:
    return await write_input_files(
        files_to_read=files_to_read,
        directory=directory,
        read_scope=read_scope,
        storage_provider=storage or InMemoryStorageProvider(),
        max_file_bytes=max_file_bytes,
        max_total_bytes=max_total_bytes,
    )


class TestFindInputFiles:
    def test_the_files_of_the_declared_inputs_and_no_other(self) -> None:
        memory = _memory(
            report=DocumentContent(url="https://files.example.com/report.pdf"),
            annexes=ListContent(items=[DocumentContent(url="https://files.example.com/annex.pdf")]),
            undeclared=DocumentContent(url="https://files.example.com/undeclared.pdf"),
        )

        files = find_input_files(working_memory=memory, input_names=["report", "annexes", "absent_optional"])

        assert [(file.input_name, file.field) for file in files] == [("report", "report"), ("annexes", "annexes[0]")]

    def test_a_url_several_values_name_is_found_once(self) -> None:
        url = "https://files.example.com/report.pdf"
        memory = _memory(report=DocumentContent(url=url), copies=ListContent(items=[DocumentContent(url=url, title="The copy")]))

        assert [file.field for file in find_input_files(working_memory=memory, input_names=["report", "copies"])] == ["report"]


class TestWriteInputFiles:
    @pytest.mark.asyncio
    async def test_every_form_of_url_is_written(self, tmp_path: Path, mocker: MockerFixture) -> None:
        directory = tmp_path / "files"
        directory.mkdir()
        local_path = tmp_path / "local notes.txt"
        local_path.write_bytes(b"local")
        mocker.patch(FETCH_TARGET, return_value=(b"fetched", "text/csv"))
        storage = InMemoryStorageProvider()
        contents: list[FileContent] = [
            _stored(storage=storage, key="org_abc/uploads/stored.pdf", data=b"stored"),
            DocumentContent(url="https://files.example.com/export?id=4"),
            DocumentContent(url=f"data:text/plain;base64,{base64.b64encode(b'inline').decode()}"),
            DocumentContent(url=str(local_path)),
            DocumentContent(url=local_path.as_uri()),
        ]

        manifest = await _write(
            files_to_read=[_to_read(content, field=f"reports[{index}]") for index, content in enumerate(contents)],
            directory=directory,
            storage=storage,
            read_scope=None,
        )

        assert [(directory / file.path).read_bytes() for file in manifest.files] == [b"stored", b"fetched", b"inline", b"local", b"local"]
        assert [file.path for file in manifest.files] == [
            "1/stored.pdf",
            "2/document.csv",
            "3/document.txt",
            "4/local notes.txt",
            "5/local notes.txt",
        ]
        assert [file.url_digest for file in manifest.files] == [entry_file_url_digest(url=content.url) for content in contents]
        assert manifest.total_bytes == sum(len(data) for data in (b"stored", b"fetched", b"inline", b"local", b"local"))

    @pytest.mark.asyncio
    async def test_two_files_of_one_name_never_meet(self, tmp_path: Path) -> None:
        storage = InMemoryStorageProvider()
        first = _stored(storage=storage, key="org_abc/uploads/aaa/report.pdf", data=b"first")
        second = _stored(storage=storage, key="org_abc/uploads/bbb/report.pdf", data=b"second")

        manifest = await _write(files_to_read=[_to_read(first), _to_read(second)], directory=tmp_path, storage=storage)

        assert [file.path for file in manifest.files] == ["1/report.pdf", "2/report.pdf"]
        assert [(tmp_path / file.path).read_bytes() for file in manifest.files] == [b"first", b"second"]

    @pytest.mark.parametrize("url", ["pipelex-storage://org_other/uploads/report.pdf", "/etc/hosts"], ids=["foreign_key", "local_path"])
    @pytest.mark.asyncio
    async def test_a_url_outside_the_read_scope_refuses_the_call_before_any_read(self, tmp_path: Path, mocker: MockerFixture, url: str) -> None:
        storage = InMemoryStorageProvider()
        allowed = _stored(storage=storage, key="org_abc/uploads/report.pdf", data=b"allowed")
        load = mocker.spy(InMemoryStorageProvider, "load_with_metadata_capped")

        with pytest.raises(UriReadRefusedError) as exc_info:
            await _write(
                files_to_read=[_to_read(allowed), _to_read(DocumentContent(url=url), field="cases[0].proof")], directory=tmp_path, storage=storage
            )

        load.assert_not_called()
        assert list(tmp_path.iterdir()) == []
        problem = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert _params(problem)["input"] == "cases"
        assert problem.location is not None
        assert problem.location.field == "cases[0].proof"
        assert url not in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_a_file_past_its_own_limit_is_refused(self, tmp_path: Path) -> None:
        storage = InMemoryStorageProvider()
        small = _stored(storage=storage, key="org_abc/uploads/small.pdf", data=b"x" * 10)
        large = _stored(storage=storage, key="org_abc/uploads/large.pdf", data=b"x" * 101)

        with pytest.raises(PipeFuncInputFileError, match="limit of 100 bytes for one file") as exc_info:
            await _write(
                files_to_read=[_to_read(small), _to_read(large, field="cases[1].proof")],
                directory=tmp_path,
                storage=storage,
                max_file_bytes=100,
                max_total_bytes=105,
            )

        problem = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert problem.code == CoreCode.INPUT_TOO_LARGE
        assert _params(problem) == {"input": "cases", "limit": 100, "size": 101, "unit": "bytes"}
        assert problem.location is not None
        assert problem.location.field == "cases[1].proof"
        # The file already written went with the failure.
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.asyncio
    async def test_files_past_the_limit_of_the_call_are_refused(self, tmp_path: Path) -> None:
        storage = InMemoryStorageProvider()
        first = _stored(storage=storage, key="org_abc/uploads/first.pdf", data=b"x" * 80)
        second = _stored(storage=storage, key="org_abc/uploads/second.pdf", data=b"x" * 70)

        with pytest.raises(PipeFuncInputFileError, match="limit of 149 bytes for all of them") as exc_info:
            await _write(
                files_to_read=[_to_read(first), _to_read(second, field="annex")],
                directory=tmp_path,
                storage=storage,
                max_file_bytes=100,
                max_total_bytes=149,
            )

        problem = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert problem.code == CoreCode.INPUT_TOO_LARGE
        assert _params(problem) == {"input": "annex", "limit": 149, "size": 150, "unit": "bytes"}
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.asyncio
    async def test_files_reaching_the_limits_exactly_pass(self, tmp_path: Path) -> None:
        storage = InMemoryStorageProvider()
        files = [
            _to_read(_stored(storage=storage, key=f"org_abc/uploads/{name}.pdf", data=data))
            for name, data in (("first", b"x" * 100), ("second", b"x" * 50), ("empty", b""))
        ]

        manifest = await _write(files_to_read=files, directory=tmp_path, storage=storage, max_file_bytes=100, max_total_bytes=150)

        assert [file.size for file in manifest.files] == [100, 50, 0]

    @pytest.mark.asyncio
    async def test_one_file_is_held_at_a_time(self, tmp_path: Path, mocker: MockerFixture) -> None:
        """Each file is on disk before the next one is read."""
        storage = InMemoryStorageProvider()
        files = [_to_read(_stored(storage=storage, key=f"org_abc/uploads/{number}.pdf", data=b"x")) for number in (1, 2, 3)]
        written_before_each_read: list[int] = []
        load = InMemoryStorageProvider.load_with_metadata_capped

        async def _load(provider: InMemoryStorageProvider, **kwargs: Any) -> Any:
            written_before_each_read.append(len(list(tmp_path.glob("*/*"))))
            return await load(provider, **kwargs)

        mocker.patch.object(InMemoryStorageProvider, "load_with_metadata_capped", _load)

        await _write(files_to_read=files, directory=tmp_path, storage=storage)

        assert written_before_each_read == [0, 1, 2]

    @pytest.mark.parametrize(
        ("url", "code"),
        [
            ("pipelex-storage://org_abc/uploads/missing.pdf", CoreCode.INPUT_REFERENCE_NOT_FOUND),
            ("/no/such/secret-directory/report.pdf", CoreCode.INPUT_REFERENCE_NOT_FOUND),
            ("data:application/pdf;base64,QUJ", CoreCode.INPUT_FILE_UNREADABLE),
        ],
        ids=["stored", "local", "bad_base64"],
    )
    @pytest.mark.asyncio
    async def test_a_file_that_cannot_be_read_names_its_input_and_never_its_url(self, tmp_path: Path, url: str, code: CoreCode) -> None:
        with pytest.raises(PipeFuncInputFileError) as exc_info:
            await _write(files_to_read=[_to_read(DocumentContent(url=url), field="cases[0].proof")], directory=tmp_path, read_scope=None)

        problem = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert problem.code == code
        assert _params(problem)["input"] == "cases"
        assert problem.location is not None
        assert problem.location.field == "cases[0].proof"
        assert "cases[0].proof" in str(exc_info.value)
        assert url not in str(exc_info.value)
        assert "secret-directory" not in str(exc_info.value)
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.asyncio
    async def test_a_local_directory_is_not_a_file(self, tmp_path: Path) -> None:
        with pytest.raises(PipeFuncInputFileError) as exc_info:
            await _write(files_to_read=[_to_read(DocumentContent(url=str(tmp_path)))], directory=tmp_path, read_scope=None, max_file_bytes=10**9)

        assert exc_info.value.resolve_error_code() == CoreCode.INPUT_FILE_UNREADABLE
        assert str(tmp_path) not in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_a_url_that_does_not_answer_stays_one_to_retry(self, tmp_path: Path, mocker: MockerFixture) -> None:
        fetch_error = RemoteFileFetchError("The request timed out", host="files.example.com", reason="the request timed out")
        mocker.patch(FETCH_TARGET, side_effect=fetch_error.with_error_code(CoreCode.INPUT_URL_UNREACHABLE))

        with pytest.raises(PipeFuncInputFileError) as exc_info:
            await _write(files_to_read=[_to_read(DocumentContent(url="https://files.example.com/a.pdf?signature=secret"))], directory=tmp_path)

        problem = exc_info.value.to_problem(view=ProblemView.CALLER)
        assert problem.code == CoreCode.INPUT_URL_UNREACHABLE
        assert _params(problem) == {"input": "report", "host": "files.example.com"}
        assert "secret" not in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_a_private_address_keeps_its_security_refusal(self, tmp_path: Path, mocker: MockerFixture) -> None:
        mocker.patch(FETCH_TARGET, side_effect=SsrfBlockedError("Refused"))

        with pytest.raises(SsrfBlockedError) as exc_info:
            await _write(files_to_read=[_to_read(DocumentContent(url="https://files.example.com/a.pdf"))], directory=tmp_path)

        assert exc_info.value.given_params["input"] == "report"


class TestLocalFileName:
    @pytest.mark.parametrize(
        ("content", "head", "read_mime_type", "expected"),
        [
            pytest.param(DocumentContent(url="https://x.example/a", filename="Q3 budget.xlsx"), b"", None, "Q3 budget.xlsx", id="kept"),
            pytest.param(DocumentContent(url="https://x.example/a", filename="../../etc/passwd.txt"), b"", None, "passwd.txt", id="climbing"),
            pytest.param(DocumentContent(url="https://x.example/a", filename="C:\\Users\\me\\a.pdf"), b"", None, "a.pdf", id="windows_path"),
            pytest.param(DocumentContent(url="https://x.example/a", filename=".."), b"", "application/pdf", "document.pdf", id="dots"),
            pytest.param(DocumentContent(url="https://x.example/a", filename="budget"), b"", XLSX_MIME_TYPE, "budget.xlsx", id="type_read"),
            pytest.param(
                DocumentContent(url="https://x.example/a", filename="budget v1.2", mime_type=XLSX_MIME_TYPE),
                b"",
                None,
                "budget v1.2.xlsx",
                id="a_number_is_no_extension",
            ),
            pytest.param(ImageContent(url="https://x.example/a"), PNG_HEAD, None, "image.png", id="image_by_its_bytes"),
            pytest.param(AudioContent(url="https://x.example/a"), b"", "audio/mpeg", "audio.mp3", id="audio"),
            pytest.param(DocumentContent(url="https://x.example/dir/Annual%20report.pdf?sig=abc"), b"", None, "Annual report.pdf", id="http_name"),
            pytest.param(DocumentContent(url="https://x.example/report.php"), b"", "application/pdf", "document.pdf", id="http_script"),
            pytest.param(DocumentContent(url="https://x.example/a%2F..%2Fb.pdf"), b"", None, "b.pdf", id="http_encoded_separator"),
            pytest.param(DocumentContent(url="https://x.example/a", filename="manifest.json"), b"", None, "manifest.json", id="manifest"),
            pytest.param(DocumentContent(url="https://x.example/a", filename="a\x00b\n.pdf"), b"", None, None, id="control_characters"),
            pytest.param(DocumentContent(url="https://x.example/a", filename="a\ud800.pdf"), b"", None, None, id="lone_surrogate"),
            pytest.param(DocumentContent(url="https://x.example/a"), b"", None, "document", id="nothing_known"),
        ],
    )
    def test_the_name_is_safe_and_keeps_or_gains_its_extension(
        self, tmp_path: Path, content: FileContent, head: bytes, read_mime_type: str | None, expected: str | None
    ) -> None:
        name = local_file_name(content=content, head=head, read_mime_type=read_mime_type)

        if expected is not None:
            assert name == expected
        assert Path(name).name == name
        assert "\x00" not in name
        (tmp_path / name).write_bytes(b"")
        assert [path.suffix for path in tmp_path.iterdir()] == [Path(name).suffix]

    def test_a_long_name_is_cut_and_keeps_its_extension(self) -> None:
        name = local_file_name(content=DocumentContent(url="https://x.example/a", filename="é" * 400 + ".xlsx"), head=b"", read_mime_type=None)

        assert len(name.encode("utf-8")) <= 255
        assert name.endswith(".xlsx")


class TestReadInputFilePaths:
    @pytest.mark.asyncio
    async def test_the_manifest_gives_each_file_by_the_digest_of_its_url(self, tmp_path: Path) -> None:
        storage = InMemoryStorageProvider()
        report = _stored(storage=storage, key="org_abc/uploads/report.pdf", data=b"report")
        manifest = await _write(files_to_read=[_to_read(report)], directory=tmp_path, storage=storage)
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


class TestMemoryWithInputFiles:
    @pytest.mark.asyncio
    async def test_the_files_live_as_long_as_the_call(self, tmp_path: Path, mocker: MockerFixture) -> None:
        mocker.patch.object(tempfile, "tempdir", str(tmp_path))
        storage = InMemoryStorageProvider()
        memory = _memory(report=_stored(storage=storage, key="org_abc/uploads/report.pdf", data=b"report"))

        async with memory_with_input_files(
            working_memory=memory, input_names=["report"], read_scope=READ_SCOPE, storage_provider=storage
        ) as call_memory:
            path = call_memory.file_path(call_memory.get_stuff_as_document(name="report"))
            assert path.read_bytes() == b"report"

        assert not path.exists()
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.asyncio
    async def test_a_failed_read_leaves_nothing_behind(self, tmp_path: Path, mocker: MockerFixture) -> None:
        mocker.patch.object(tempfile, "tempdir", str(tmp_path))
        memory = _memory(report=DocumentContent(url="pipelex-storage://org_abc/uploads/missing.pdf"))

        with pytest.raises(PipeFuncInputFileError):
            async with memory_with_input_files(
                working_memory=memory, input_names=["report"], read_scope=READ_SCOPE, storage_provider=InMemoryStorageProvider()
            ):
                pytest.fail("The function must not run")

        assert list(tmp_path.iterdir()) == []

    @pytest.mark.asyncio
    async def test_inputs_holding_no_file_touch_no_disk(self, mocker: MockerFixture) -> None:
        make_directory = mocker.patch("pipelex.pipe_operators.func.pipe_func_input_files.tempfile.mkdtemp")

        async with memory_with_input_files(
            working_memory=WorkingMemoryFactory.make_empty(), input_names=["report"], read_scope=None, storage_provider=InMemoryStorageProvider()
        ):
            make_directory.assert_not_called()

    @pytest.mark.asyncio
    async def test_two_calls_at_once_each_have_their_copy(self) -> None:
        storage = InMemoryStorageProvider()
        memory = _memory(report=_stored(storage=storage, key="org_abc/uploads/report.pdf", data=b"report"))
        both_open = asyncio.Barrier(2)

        async def _call(marker: bytes) -> tuple[Path, bytes]:
            async with memory_with_input_files(
                working_memory=memory, input_names=["report"], read_scope=READ_SCOPE, storage_provider=storage
            ) as call_memory:
                path = call_memory.file_path(call_memory.get_stuff_as_document(name="report"))
                path.write_bytes(marker)
                await both_open.wait()
                return path, path.read_bytes()

        (first_path, first_data), (second_path, second_data) = await asyncio.gather(_call(b"first"), _call(b"second"))

        assert first_path != second_path
        assert (first_data, second_data) == (b"first", b"second")
