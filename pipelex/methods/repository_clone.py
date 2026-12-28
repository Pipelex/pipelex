"""A method package's repository, cloned without its files: what the commit holds is listed first, and brought in by name.

A repository can hold far more than the package a reference names, and its files can take far more room written out than
they took to download. So the clone here is one commit deep, writes no file out and asks the repository to leave the
files' contents out (`--filter=blob:none`): it brings the commit and its directory listings. The fetch
(`pipelex.methods.fetching`) then lists what the commit holds, downloads the contents it chooses, reads their sizes, and
only then writes files out. A repository that ignores the filter, such as one on a local path, sends every content
with the clone; the rest is the same, and what is asked for later is already there.

While a git command brings something over the network, the bytes git has stored are counted several times a second. The
work policy is asked with all that was downloaded so far (`WorkPlace.METHOD_REPOSITORY_CLONE`), and whoever else bounds the
clone with what it holds, and the command is stopped, with the processes it started, as soon as one of them refuses. A download can also be
stopped once it weighs more than what is asked for can. All of them end within one time limit, counted from the start of the clone.
"""

import os
import signal
import subprocess  # ruff: ignore[suspicious-subprocess-import]
import sys
import tempfile
import threading
from collections.abc import Callable, Generator, Iterable
from pathlib import Path
from time import monotonic
from typing import NamedTuple

from mthds.package.exceptions import VCSFetchError

from pipelex.methods.fetch_git import isolated_git_environment
from pipelex.system.caller_identity import CallerIdentity
from pipelex.system.work_policy import WorkMeasure, WorkPlace, check_work

# How often the bytes a git command has stored are counted while it runs.
_POLL_SECONDS = 0.1
# A content over this size goes through git piece by piece, never whole in memory. What git downloads stays in one pack,
# as it was sent, rather than being unpacked into a file per object, and no maintenance runs on a clone soon removed.
_GIT_CONFIG = (
    "-c",
    "core.bigFileThreshold=1m",
    "-c",
    "fetch.unpackLimit=1",
    "-c",
    "gc.auto=0",
    "-c",
    "maintenance.auto=false",
)
_READ_CHUNK_BYTES = 64 * 1024
# Every conversion a checkout can make, turned off for every file: `!` unsets what has no off value.
_RAW_ATTRIBUTES = "* -text -eol -ident -filter !working-tree-encoding\n"

_MODE_SYMLINK = "120000"
_MODE_REGULAR_PREFIX = "100"


class CommitEntry(NamedTuple):
    """One entry of the commit's tree: a file, a symbolic link, a directory or a submodule, by its path in the repository."""

    mode: str
    object_sha: str
    path: str

    @property
    def is_file(self) -> bool:
        return self.mode.startswith(_MODE_REGULAR_PREFIX)

    @property
    def is_symlink(self) -> bool:
        return self.mode == _MODE_SYMLINK


def _end_process(*, process: "subprocess.Popen[bytes]") -> None:
    """Stop a git command still running, and the processes it started, which hold its connection."""
    if process.poll() is not None:
        return
    if sys.platform == "win32":
        process.kill()
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            # It ended meanwhile.
            pass
    process.wait()


class RepositoryClone:
    """A clone of the repository a method package is fetched from, and the git commands that fill and read it.

    Attributes:
        clone_url: The URL the repository is cloned from.
        clone_dir: The directory it is cloned into.
    """

    def __init__(
        self,
        *,
        clone_url: str,
        clone_dir: Path,
        timeout_seconds: float,
        caller_identity: CallerIdentity | None = None,
        ensure_clone_size: Callable[[int], None] | None = None,
    ) -> None:
        """Describe the clone, before anything runs.

        Args:
            clone_url: The URL the repository is cloned from.
            clone_dir: The directory to clone into.
            timeout_seconds: How long everything the clone runs may take, from now.
            caller_identity: The caller the repository is cloned for, None reading the ambient one.
            ensure_clone_size: Called with the bytes git has stored so far, as they grow; what it raises stops git.
        """
        self.clone_url = clone_url
        self.clone_dir = clone_dir
        self._timeout_seconds = timeout_seconds
        self._deadline = monotonic() + timeout_seconds
        self._caller_identity = caller_identity
        self._ensure_clone_size = ensure_clone_size
        self._fetched_shas: set[str] = set()
        self._discarded_bytes = 0

    @property
    def is_unanswered(self) -> bool:
        """Whether the clone's time ran out before the repository sent anything, so it would have for any commit of it."""
        return monotonic() >= self._deadline and self._stored_bytes() + self._discarded_bytes == 0

    def _stored_bytes(self) -> int:
        """The bytes git has stored in the clone, the part of a download still under way included."""
        stored_bytes = 0
        for dir_path, _dir_names, file_names in os.walk(self.clone_dir / ".git" / "objects"):
            for file_name in file_names:
                try:
                    stored_bytes += (Path(dir_path) / file_name).stat().st_size
                except FileNotFoundError:
                    # Git renamed or removed it since it was listed.
                    continue
        return stored_bytes

    def _ensure_may_go_on(self, *, stored_bytes: int) -> None:
        check_work(
            place=WorkPlace.METHOD_REPOSITORY_CLONE,
            # The policy is told all that was downloaded, what was removed since included.
            amounts={WorkMeasure.BYTES: stored_bytes + self._discarded_bytes},
            caller_identity=self._caller_identity,
        )
        if self._ensure_clone_size is not None:
            self._ensure_clone_size(stored_bytes)

    def _remove_partial_downloads(self) -> None:
        """Remove what a stopped git command left of the packs it was storing."""
        for partial_path in (self.clone_dir / ".git" / "objects" / "pack").glob("tmp_*"):
            partial_path.unlink(missing_ok=True)

    def run_transfer(self, *, args: list[str], task: str, stdin_bytes: bytes = b"", max_received_bytes: int | None = None) -> bool:
        """Run a git command that may reach the repository, counting what it stores before it starts and as it runs.

        Args:
            args: The command, after `git`.
            task: What the command does, as the infinitive the failure's message names it by, such as `clone '<url>'`.
            stdin_bytes: What the command reads on its standard input.
            max_received_bytes: The bytes this command may store: while it runs past them it is stopped, and what it stored is removed.

        Returns:
            Whether the command ran to its end, False when it was stopped past `max_received_bytes`.

        Raises:
            VCSFetchError: git is not installed, the command failed, or the clone's time ran out.
            WorkRefusedError: The work policy refuses the bytes stored so far.
        """
        stored_before = self._stored_bytes()
        self._ensure_may_go_on(stored_bytes=stored_before)
        is_stopped = False
        with tempfile.TemporaryFile() as stdin_file, tempfile.TemporaryFile() as stderr_file:
            stdin_file.write(stdin_bytes)
            stdin_file.seek(0)
            try:
                process = subprocess.Popen(  # ruff: ignore[subprocess-without-shell-equals-true]
                    ["git", *_GIT_CONFIG, *args],  # ruff: ignore[start-process-with-partial-path]
                    env=isolated_git_environment(clone_url=self.clone_url),
                    stdin=stdin_file,
                    stdout=subprocess.DEVNULL,
                    stderr=stderr_file,
                    # A group of its own, so that stopping it stops the processes it started too.
                    start_new_session=True,
                )
            except FileNotFoundError as exc:
                msg = "git is not installed or not found on PATH"
                raise VCSFetchError(msg) from exc
            try:
                return_code: int | None = None
                while return_code is None and not is_stopped:
                    try:
                        return_code = process.wait(timeout=min(_POLL_SECONDS, max(self._deadline - monotonic(), 0.0)))
                    except subprocess.TimeoutExpired as exc:
                        if monotonic() >= self._deadline:
                            raise self._timed_out(task=task) from exc
                    if not return_code:
                        stored_bytes = self._stored_bytes()
                        self._ensure_may_go_on(stored_bytes=stored_bytes)
                        # One that already ended has spent its bytes: what it brought is kept, and its sizes read.
                        is_stopped = return_code is None and max_received_bytes is not None and stored_bytes - stored_before > max_received_bytes
            finally:
                _end_process(process=process)
            if is_stopped:
                stored_bytes = self._stored_bytes()
                self._remove_partial_downloads()
                self._discarded_bytes += stored_bytes - self._stored_bytes()
                return False
            if return_code != 0:
                stderr_file.seek(0)
                msg = f"Failed to {task}: {stderr_file.read().decode('utf-8', errors='replace').strip()}"
                raise VCSFetchError(msg)
        return True

    def _timed_out(self, *, task: str) -> VCSFetchError:
        msg = f"Timed out trying to {task} within {self._timeout_seconds:g} seconds"
        return VCSFetchError(msg)

    def bring_contents(self, *, object_shas: Iterable[str], task: str, max_received_bytes: int) -> bool:
        """Download these contents, by object id, in one request; those already in the clone are not downloaded again.

        They stay packed as they were sent: nothing is written out.

        Args:
            object_shas: The contents to download.
            task: What the download does, as the infinitive the failure's message names it by.
            max_received_bytes: The most bytes git may store for them: past it the download is stopped.

        Returns:
            Whether the clone holds them all, False when the download was stopped.

        Raises:
            VCSFetchError: The download failed or the clone's time ran out.
            WorkRefusedError: The work policy refuses the bytes stored so far.
        """
        missing_shas = sorted(set(object_shas) - self._fetched_shas)
        if not missing_shas:
            return True
        is_complete = self.run_transfer(
            args=[
                "-C",
                str(self.clone_dir),
                # The contents are asked for by name, so there is nothing to negotiate from the commits the clone holds.
                "-c",
                "fetch.negotiationAlgorithm=noop",
                "fetch",
                "origin",
                "--quiet",
                "--no-tags",
                "--no-write-fetch-head",
                "--recurse-submodules=no",
                "--filter=blob:none",
                "--stdin",
            ],
            task=task,
            stdin_bytes="".join(f"{object_sha}\n" for object_sha in missing_shas).encode("ascii"),
            max_received_bytes=max_received_bytes,
        )
        if is_complete:
            self._fetched_shas.update(missing_shas)
        return is_complete

    def write_files(self, *, paths: Iterable[str], task: str) -> None:
        """Write these files of the commit into the clone, and nothing else, each byte for byte as the commit stores it.

        A `.gitattributes` of the repository can have a checkout write a file in another encoding, with other line endings or
        with text of git's own, up to many times its size. The clone's own attributes, which git reads first, turn that off, so
        the sizes `content_sizes` gives are the sizes written.

        Args:
            paths: The files, by their paths in the repository.
            task: What the writing is for, as the infinitive the failure's message names it by.

        Raises:
            VCSFetchError: git could not write them, or the clone's time ran out.
            WorkRefusedError: The work policy refuses the bytes stored so far.
        """
        info_dir = self.clone_dir / ".git" / "info"
        try:
            info_dir.mkdir(exist_ok=True)
            (info_dir / "attributes").write_text(_RAW_ATTRIBUTES, encoding="ascii")
        except OSError as exc:
            msg = f"Failed to {task}: {exc.strerror}"
            raise VCSFetchError(msg) from exc
        self.run_transfer(
            args=[
                "--literal-pathspecs",
                "-C",
                str(self.clone_dir),
                "checkout",
                "--quiet",
                "HEAD",
                "--pathspec-from-file=-",
                "--pathspec-file-nul",
            ],
            task=task,
            stdin_bytes=b"".join(os.fsencode(path) + b"\0" for path in paths),
        )

    def commit_entries(self, *, directory: str | None = None, name: str | None = None) -> Generator[CommitEntry, None, None]:
        """The entries of the commit's tree, read as git lists them, so a caller that stops early stops git too.

        Args:
            directory: The directory whose files, links and submodules are listed, at any depth; None lists the whole
                repository, its directories included.
            name: List only the entries of this name.

        Raises:
            VCSFetchError: git could not list the commit, or the clone's time ran out.
        """
        task = f"list the files of '{self.clone_url}'"
        args = ["ls-tree", "-r", "-z", "--full-tree"]
        args += ["-t", "HEAD"] if directory is None else ["HEAD", "--", f":(literal){directory}"]
        raw_name = name.encode() if name is not None else None
        try:
            process = subprocess.Popen(  # ruff: ignore[subprocess-without-shell-equals-true]
                ["git", "-C", str(self.clone_dir), *args],  # ruff: ignore[start-process-with-partial-path]
                env=isolated_git_environment(clone_url=None),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except FileNotFoundError as exc:
            msg = "git is not installed or not found on PATH"
            raise VCSFetchError(msg) from exc
        # Reading its output blocks, so a timer ends the command when the clone's time runs out.
        timed_out = threading.Event()

        def end_in_time() -> None:
            timed_out.set()
            _end_process(process=process)

        timer = threading.Timer(max(self._deadline - monotonic(), 0.0), end_in_time)
        timer.daemon = True
        timer.start()
        try:
            with process:
                try:
                    if process.stdout is None:
                        # Unreachable: the command was started with its output piped.
                        return
                    pending = b""
                    while chunk := process.stdout.read(_READ_CHUNK_BYTES):
                        *records, pending = (pending + chunk).split(b"\0")
                        for record in records:
                            if raw_name is None or record.partition(b"\t")[2].rpartition(b"/")[2] == raw_name:
                                yield _parse_entry(record=record)
                    return_code = process.wait()
                finally:
                    _end_process(process=process)
        finally:
            timer.cancel()
        if timed_out.is_set():
            raise self._timed_out(task=task)
        if return_code != 0:
            msg = f"Failed to {task}: git exited with status {return_code}"
            raise VCSFetchError(msg)

    def _read_objects(self, *, batch_option: str, object_shas: list[str]) -> bytes:
        task = f"read the files of '{self.clone_url}'"
        try:
            result = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
                ["git", "-C", str(self.clone_dir), *_GIT_CONFIG, "cat-file", batch_option],  # ruff: ignore[start-process-with-partial-path]
                env=isolated_git_environment(clone_url=None),
                input="".join(f"{object_sha}\n" for object_sha in object_shas).encode("ascii"),
                capture_output=True,
                check=True,
                timeout=max(self._deadline - monotonic(), 0.0),
            )
        except FileNotFoundError as exc:
            msg = "git is not installed or not found on PATH"
            raise VCSFetchError(msg) from exc
        except subprocess.CalledProcessError as exc:
            msg = f"Failed to {task}: {exc.stderr.decode('utf-8', errors='replace').strip()}"
            raise VCSFetchError(msg) from exc
        except subprocess.TimeoutExpired as exc:
            raise self._timed_out(task=task) from exc
        return result.stdout

    def content_sizes(self, *, object_shas: Iterable[str]) -> dict[str, int]:
        """The size of each of these contents once written out, by object id, read without unpacking any.

        Raises:
            VCSFetchError: The clone does not hold one of them, or git could not read it.
        """
        unique_shas = sorted(set(object_shas))
        if not unique_shas:
            return {}
        sizes: dict[str, int] = {}
        for line in self._read_objects(batch_option="--batch-check", object_shas=unique_shas).decode("ascii").splitlines():
            sizes.update(_parse_object_header(header=line, clone_url=self.clone_url))
        return sizes

    def contents(self, *, object_shas: Iterable[str]) -> dict[str, bytes]:
        """These contents, by object id, held in memory together: the caller reads their sizes first.

        Raises:
            VCSFetchError: The clone does not hold one of them, or git could not read it.
        """
        unique_shas = sorted(set(object_shas))
        if not unique_shas:
            return {}
        output = self._read_objects(batch_option="--batch", object_shas=unique_shas)
        contents: dict[str, bytes] = {}
        cursor = 0
        while cursor < len(output):
            header_end = output.index(b"\n", cursor)
            for object_sha, size in _parse_object_header(header=output[cursor:header_end].decode("ascii"), clone_url=self.clone_url).items():
                start = header_end + 1
                contents[object_sha] = output[start : start + size]
                cursor = start + size + 1
        return contents


def _parse_entry(*, record: bytes) -> CommitEntry:
    """An entry `git ls-tree -z` lists: `<mode> <type> <object id>`, a tab, and its path, which may not be UTF-8 text."""
    header, _, raw_path = record.partition(b"\t")
    mode, _, rest = header.decode("ascii").partition(" ")
    object_sha = rest.partition(" ")[2]
    return CommitEntry(mode=mode, object_sha=object_sha, path=os.fsdecode(raw_path))


def _parse_object_header(*, header: str, clone_url: str) -> dict[str, int]:
    """The object id and the size a line of `git cat-file` gives, `<object id> <type> <size>`.

    Raises:
        VCSFetchError: The clone does not hold the object, which the repository then did not send.
    """
    parts = header.split(" ")
    if len(parts) != 3:
        msg = f"Failed to read the files of '{clone_url}': the repository did not send the object {parts[0]}"
        raise VCSFetchError(msg)
    return {parts[0]: int(parts[2])}
