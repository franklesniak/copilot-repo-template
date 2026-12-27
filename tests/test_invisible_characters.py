"""Portable checks for the Markdown invisible-character detector."""

from __future__ import annotations

import ast
import errno
import hashlib
import inspect
import io
import math
import ntpath
import os
import shutil
import stat
import subprocess
import sys
import time
import unicodedata
import unittest
from collections.abc import Callable, Iterator
from contextlib import chdir, contextmanager, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import IO, BinaryIO, ClassVar, Literal
from unittest.mock import DEFAULT, patch

SCRIPTS = Path(__file__).resolve().parents[1] / ".github" / "scripts"
sys.path.insert(0, str(SCRIPTS))

from check_invisible_characters import (  # noqa: E402
    UnicodePolicy,
    escape_filename,
    iter_findings,
    load_unicode_policy,
    main,
    scan_bytes,
)
from markdown_checked_files import (  # noqa: E402
    CheckedFile,
    InputPathError,
    alias_key,
    open_checked_file,
    resolve_input,
    same_checked_entry,
)
from markdown_explicit_files import check_files  # noqa: E402
from markdown_git_query import (  # noqa: E402
    find_git_program,
    git_environment,
    run_git_query,
    safe_index_prefix,
)
from markdown_git_records import (  # noqa: E402
    IndexEntry,
    IndexEntryCollector,
    MarkdownGitError,
    parse_worktree_status,
)
from markdown_git_worktree import (  # noqa: E402
    choose_inherited_index,
    decode_git_absolute_path,
)


def _parse_index_entries(output: bytes) -> dict[bytes, list[IndexEntry]]:
    collector = IndexEntryCollector(lambda _: True)
    collector.receive(output)
    return collector.finish()


class _NativeCommandFailure(AssertionError):
    """Keep a fixed resource-failure reason and bounded observed binary output."""

    def __init__(
        self,
        reason: str,
        standard_output: bytes,
        standard_error: bytes | None,
        process: subprocess.Popen[bytes],
    ) -> None:
        super().__init__(reason)
        self.standard_output = standard_output
        self.standard_error = standard_error
        self.process = process


def _run_native_command(
    command: list[str],
    *,
    working_directory: Path | None = None,
    environment: dict[str, str] | None = None,
    input_bytes: bytes | None = None,
    discard_standard_input: bool = False,
    standard_error_mode: Literal["capture", "merge", "inherit"] = "capture",
    timeout_seconds: float = 30,
    maximum_output_bytes: int = 1024 * 1024,
    cleanup_seconds: float = 1,
) -> subprocess.CompletedProcess[bytes]:
    """Run one native fixture with finite binary I/O and direct-child cleanup.

    Raw nonblocking pipes fairly service both captured channels and complete stdin.
    Each retained channel buffer holds at most maximum_output_bytes. Normal collection
    reads at most 64 KiB, exceeding remaining capacity by at most one detection byte.
    Post-stop collection reads at most 64 KiB and discards bytes beyond remaining capacity.
    Result conversion can briefly copy each retained buffer.
    Execution is checked against timeout_seconds; after observed child exit, collection
    lasts at most cleanup_seconds. Stop/reap gets one cleanup_seconds wait, then at most
    cleanup_seconds of nonblocking collection within the retained-byte caps. No reader
    or writer worker survives return. An inherited-pipe descendant is the fixture's
    separate cleanup responsibility, not an EOF assumption or an unowned kill target.
    """
    if not all(math.isfinite(value) and value > 0 for value in (timeout_seconds, cleanup_seconds)):
        raise ValueError("Native fixture time budgets must be positive and finite")
    if maximum_output_bytes <= 0:
        raise ValueError("Native fixture output budget must be positive")
    if input_bytes is not None and discard_standard_input:
        raise ValueError("Native fixture stdin cannot be both bytes and discarded")
    if standard_error_mode not in {"capture", "merge", "inherit"}:
        raise ValueError("Native fixture stderr mode is invalid")

    standard_input = (
        subprocess.PIPE
        if input_bytes is not None
        else subprocess.DEVNULL if discard_standard_input else None
    )
    standard_error = {
        "capture": subprocess.PIPE,
        "merge": subprocess.STDOUT,
        "inherit": None,
    }[standard_error_mode]
    output_buffer, error_buffer = bytearray(), bytearray()
    process: subprocess.Popen[bytes] | None = None
    input_pipe: IO[bytes] | None = None
    input_view = memoryview(b"" if input_bytes is None else input_bytes)
    input_position = 0
    failure_reason: str | None = None
    captured: list[tuple[IO[bytes], bytearray, str]] = []
    execution_deadline = time.monotonic() + timeout_seconds
    collection_deadline: float | None = None

    def close_input() -> None:
        nonlocal input_pipe
        stream, input_pipe = input_pipe, None
        if stream is not None:
            try:
                stream.close()
            except OSError as error:
                if not (
                    isinstance(error, BrokenPipeError)
                    or os.name == "nt"
                    and error.errno == errno.EINVAL
                ):
                    raise

    try:
        process = subprocess.Popen(
            command,
            cwd=working_directory,
            env=environment,
            stdin=standard_input,
            stdout=subprocess.PIPE,
            stderr=standard_error,
            bufsize=0,
        )
        assert process.stdout is not None
        captured.append((process.stdout, output_buffer, "stdout"))
        if process.stderr is not None:
            captured.append((process.stderr, error_buffer, "stderr"))
        for stream, _, _ in captured:
            os.set_blocking(stream.fileno(), False)
        input_pipe = process.stdin
        if input_pipe is not None:
            os.set_blocking(input_pipe.fileno(), False)
            if not input_view:
                close_input()

        while True:
            now = time.monotonic()
            return_code = process.poll()
            if return_code is None and now >= execution_deadline:
                failure_reason = "Native fixture exceeded its execution time budget"
                break
            if return_code is not None:
                close_input()
                if collection_deadline is None:
                    collection_deadline = now + cleanup_seconds
                if not captured:
                    break
                if now >= collection_deadline:
                    failure_reason = "Native fixture pipes remained open after direct-child exit"
                    break

            progressed = False
            for stream, retained, channel in tuple(captured):
                remaining = maximum_output_bytes - len(retained)
                try:
                    chunk = os.read(stream.fileno(), min(65536, remaining + 1))
                except BlockingIOError:
                    continue
                if not chunk:
                    stream.close()
                    captured.remove((stream, retained, channel))
                    progressed = True
                elif len(chunk) > remaining:
                    retained.extend(chunk[:remaining])
                    failure_reason = f"Native fixture exceeded its {channel} byte budget"
                    break
                else:
                    retained.extend(chunk)
                    progressed = True
            if failure_reason is not None:
                break

            if input_pipe is not None:
                try:
                    written = os.write(
                        input_pipe.fileno(), input_view[input_position : input_position + 4096]
                    )
                except BlockingIOError:
                    written = 0
                except OSError as error:
                    if not (
                        isinstance(error, BrokenPipeError)
                        or os.name == "nt"
                        and error.errno == errno.EINVAL
                    ):
                        raise
                    close_input()
                    written = 0
                if written:
                    input_position += written
                    progressed = True
                if input_pipe is not None and input_position == len(input_view):
                    close_input()
                    progressed = True
            if not progressed:
                time.sleep(0.005)
    finally:
        if process is not None:
            stopped_child = process.poll() is None
            if stopped_child:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
            try:
                process.wait(timeout=cleanup_seconds)
            except subprocess.TimeoutExpired:
                detail = "Native fixture direct child did not stop within cleanup budget"
                failure_reason = (
                    detail if failure_reason is None else failure_reason + "; " + detail
                )
            if stopped_child:
                # A launcher can finish before its interpreter releases inherited pipes.
                stop_collection_deadline = time.monotonic() + cleanup_seconds
                while captured and time.monotonic() < stop_collection_deadline:
                    progressed = False
                    for stream, retained, channel in tuple(captured):
                        if time.monotonic() >= stop_collection_deadline:
                            break
                        try:
                            chunk = os.read(stream.fileno(), 65536)
                        except BlockingIOError:
                            continue
                        except OSError as error:
                            detail = (
                                f"Native fixture post-stop read failed ({type(error).__name__})"
                            )
                            failure_reason = (
                                detail if failure_reason is None else failure_reason + "; " + detail
                            )
                            captured.remove((stream, retained, channel))
                            progressed = True
                            continue
                        if not chunk:
                            try:
                                stream.close()
                            except OSError as error:
                                detail = f"Native fixture post-stop close failed ({type(error).__name__})"
                                failure_reason = (
                                    detail
                                    if failure_reason is None
                                    else failure_reason + "; " + detail
                                )
                            captured.remove((stream, retained, channel))
                        else:
                            remaining = maximum_output_bytes - len(retained)
                            retained.extend(chunk[:remaining])
                        progressed = True
                    if not progressed:
                        time.sleep(0.005)
                if captured:
                    detail = "Native fixture pipes remained open after bounded stop collection"
                    failure_reason = (
                        detail if failure_reason is None else failure_reason + "; " + detail
                    )
            for process_stream in (process.stdin, process.stdout, process.stderr):
                if process_stream is not None:
                    try:
                        process_stream.close()
                    except OSError as error:
                        if not (
                            process_stream is process.stdin
                            and (
                                isinstance(error, BrokenPipeError)
                                or os.name == "nt"
                                and error.errno == errno.EINVAL
                            )
                        ):
                            detail = f"Native fixture pipe close failed ({type(error).__name__})"
                            failure_reason = (
                                detail if failure_reason is None else failure_reason + "; " + detail
                            )

    standard_output = bytes(output_buffer)
    captured_error = bytes(error_buffer) if standard_error_mode == "capture" else None
    assert process is not None
    if failure_reason is not None:
        raise _NativeCommandFailure(failure_reason, standard_output, captured_error, process)
    assert process.returncode is not None
    return subprocess.CompletedProcess(command, process.returncode, standard_output, captured_error)


class NativeCommandTests(unittest.TestCase):
    """Exercise real bounded streams, input, execution and direct-child cleanup."""

    _HOLDER_SOURCE: ClassVar[str] = """import os,sys,time
from pathlib import Path
lease=open("holder-lease","r+b",buffering=0)
try:
    if sys.platform=="win32":
        import msvcrt
        msvcrt.locking(lease.fileno(),msvcrt.LK_NBLCK,1)
    else:
        import fcntl
        fcntl.flock(lease.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
    Path("holder-ready").write_text(str(os.getpid()),encoding="ascii")
    deadline=time.monotonic()+15
    while not Path("release-holder").exists() and time.monotonic()<deadline:
        time.sleep(0.01)
    os._exit(0)
except BaseException:
    os._exit(1)
"""

    def test_small_separate_channels_and_environment(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            environment = dict(os.environ)
            environment["NATIVE_FIXTURE_MARKER"] = "controlled"
            child = (
                "import os,sys;"
                "assert os.environ['NATIVE_FIXTURE_MARKER']=='controlled';"
                "assert os.path.samefile('.',sys.argv[1]);"
                "os.write(1,b'out');os.write(2,b'err')"
            )
            result = _run_native_command(
                [sys.executable, "-S", "-c", child, str(root)],
                working_directory=root,
                environment=environment,
                maximum_output_bytes=3,
            )
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"out", b"err"))

    def test_actual_merged_order_and_binary_content(self) -> None:
        child = "import os;os.write(1,b'head\\x00');os.write(2,b'middle\\xff');os.write(1,b'tail')"
        result = _run_native_command(
            [sys.executable, "-S", "-c", child], standard_error_mode="merge"
        )
        self.assertEqual(
            (result.returncode, result.stdout, result.stderr), (0, b"head\x00middle\xfftail", None)
        )

    def test_complete_large_binary_stdin_is_independent_of_output_budget(self) -> None:
        content = b"\x00\xff\x80" * 700_000
        child = (
            "import hashlib,sys;"
            "content=sys.stdin.buffer.read();"
            "sys.stdout.buffer.write(str(len(content)).encode()+b':'+hashlib.sha256(content).hexdigest().encode())"
        )
        result = _run_native_command(
            [sys.executable, "-S", "-c", child],
            input_bytes=content,
            maximum_output_bytes=128,
        )
        expected = str(len(content)).encode() + b":" + hashlib.sha256(content).hexdigest().encode()
        self.assertGreater(len(content), 1024 * 1024)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, expected, b""))

    def test_separate_channel_pressure_while_feeding_stdin(self) -> None:
        content = b"\x00\xff" * 600_000
        child = """import hashlib,os,sys,threading
first=threading.Thread(target=os.write,args=(1,b"x"*32768))
second=threading.Thread(target=os.write,args=(2,b"y"*32768))
first.start()
second.start()
content=sys.stdin.buffer.read()
first.join()
second.join()
os.write(1,hashlib.sha256(content).hexdigest().encode())
"""
        result = _run_native_command(
            [sys.executable, "-S", "-c", child],
            input_bytes=content,
            maximum_output_bytes=65536,
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b"x" * 32768 + hashlib.sha256(content).hexdigest().encode())
        self.assertEqual(result.stderr, b"y" * 32768)

    def _assert_stopped_failure(self, child: str, reason: str, timeout_seconds: float) -> None:
        started = time.monotonic()
        with self.assertRaisesRegex(_NativeCommandFailure, reason) as failure:
            _run_native_command(
                [sys.executable, "-S", "-c", child],
                maximum_output_bytes=1024,
                timeout_seconds=timeout_seconds,
                cleanup_seconds=0.5,
            )
        process = failure.exception.process
        try:
            self.assertIsNotNone(
                process.poll(), "owned child must be stopped before failure returns"
            )
            for stream in (process.stdin, process.stdout, process.stderr):
                if stream is not None:
                    self.assertTrue(stream.closed)
            self.assertLessEqual(len(failure.exception.standard_output), 1024)
            self.assertIsNotNone(failure.exception.standard_error)
            self.assertLessEqual(len(failure.exception.standard_error or b""), 1024)
            self.assertLess(time.monotonic() - started, 4)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=2)

    def test_each_captured_channel_has_a_while_running_byte_limit(self) -> None:
        for descriptor, channel in ((1, "stdout"), (2, "stderr")):
            with self.subTest(channel=channel):
                child = f"import os,time;os.write({descriptor},b'x'*4096);time.sleep(10)"
                self._assert_stopped_failure(child, channel + " byte budget", 2)

    def test_timeout_stops_and_reaps_the_owned_child(self) -> None:
        self._assert_stopped_failure("import time;time.sleep(10)", "execution time budget", 0.2)

    def test_early_child_exit_does_not_block_large_stdin(self) -> None:
        result = _run_native_command(
            [sys.executable, "-S", "-c", "import os;os.write(1,b'done')"],
            input_bytes=b"x" * (2 * 1024 * 1024),
            timeout_seconds=2,
        )
        self.assertEqual((result.returncode, result.stdout), (0, b"done"))

    def test_explicit_empty_and_discarded_input_and_inherited_stderr(self) -> None:
        child = "import sys;sys.stdout.buffer.write(sys.stdin.buffer.read()+b'eof')"
        for discarded in (False, True):
            with self.subTest(discarded=discarded):
                result = _run_native_command(
                    [sys.executable, "-S", "-c", child],
                    input_bytes=None if discarded else b"",
                    discard_standard_input=discarded,
                    standard_error_mode="inherit",
                )
                self.assertEqual(
                    (result.returncode, result.stdout, result.stderr), (0, b"eof", None)
                )

    def _holder_lease_available(self, lease: BinaryIO) -> bool:
        """Observe the unique holder lease without confusing unrelated I/O with contention."""
        lease.seek(0)
        if sys.platform == "win32":
            import msvcrt

            try:
                msvcrt.locking(lease.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as error:
                if error.errno in {errno.EACCES, errno.EAGAIN}:
                    return False
                raise
            msvcrt.locking(lease.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            try:
                fcntl.flock(lease.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as error:
                if error.errno in {errno.EACCES, errno.EAGAIN}:
                    return False
                raise
            fcntl.flock(lease.fileno(), fcntl.LOCK_UN)
        return True

    def test_inherited_pipe_collection_and_exact_holder_cleanup_are_finite(self) -> None:
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes

            native_library = ctypes.WinDLL("kernel32", use_last_error=True)
            open_process = native_library.OpenProcess
            open_process.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            open_process.restype = wintypes.HANDLE
            wait_for_single_object = native_library.WaitForSingleObject
            wait_for_single_object.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            wait_for_single_object.restype = wintypes.DWORD
            terminate_process = native_library.TerminateProcess
            terminate_process.argtypes = [wintypes.HANDLE, wintypes.UINT]
            terminate_process.restype = wintypes.BOOL
            close_handle = native_library.CloseHandle
            close_handle.argtypes = [wintypes.HANDLE]
            close_handle.restype = wintypes.BOOL

        holder_source = self._HOLDER_SOURCE
        direct_source = """import os,subprocess,sys,time
from pathlib import Path
# Own the interpreter holder directly, rather than a Windows venv PID redirector.
holder_program=getattr(sys,"_base_executable",sys.executable)
holder_process=subprocess.Popen(
    [holder_program,"-S","-c",HOLDER_SOURCE],
    stdin=subprocess.DEVNULL,stdout=None,stderr=subprocess.DEVNULL,
)
Path("holder-process-id").write_text(str(holder_process.pid),encoding="ascii")
try:
    deadline=time.monotonic()+2
    while not Path("holder-ready").exists() and time.monotonic()<deadline:
        if holder_process.poll() is not None:
            raise AssertionError("holder exited before its lease handshake")
        time.sleep(0.01)
    if not Path("holder-ready").exists():
        raise AssertionError("holder lease handshake timed out")
except BaseException:
    if holder_process.poll() is None:
        holder_process.kill()
    holder_process.wait(timeout=1)
    raise
os._exit(0)
""".replace("HOLDER_SOURCE", repr(holder_source))

        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / "holder-lease").write_bytes(b"0")
            owned_handle: int | None = None
            with (root / "holder-lease").open("r+b", buffering=0) as lease:
                try:
                    started = time.monotonic()
                    with self.assertRaisesRegex(
                        _NativeCommandFailure, "pipes remained open after direct-child exit"
                    ) as failure:
                        _run_native_command(
                            [sys.executable, "-S", "-c", direct_source],
                            working_directory=root,
                            timeout_seconds=5,
                            cleanup_seconds=0.2,
                            maximum_output_bytes=1024,
                        )
                    self.assertEqual(failure.exception.process.poll(), 0)
                    self.assertLess(time.monotonic() - started, 4)
                    holder_identifier = int(
                        (root / "holder-process-id").read_text(encoding="ascii")
                    )
                    self.assertEqual(
                        (root / "holder-ready").read_text(encoding="ascii"),
                        str(holder_identifier),
                    )
                    self.assertGreater(holder_identifier, 0)
                    if sys.platform == "win32":
                        # Open once, then recheck the unique live lease before trusting ownership.
                        candidate_handle = open_process(0x00100001, False, holder_identifier)
                        self.assertIsInstance(candidate_handle, int)
                        assert isinstance(candidate_handle, int)
                        if self._holder_lease_available(lease):
                            close_handle(candidate_handle)
                            self.fail("holder self-expiry must not satisfy the collection witness")
                        owned_handle = candidate_handle
                    else:
                        self.assertFalse(self._holder_lease_available(lease))
                finally:
                    try:
                        (root / "release-holder").touch()
                    finally:
                        wait_result, handle_closed = 0, True
                        if sys.platform == "win32" and owned_handle is not None:
                            try:
                                wait_result = wait_for_single_object(owned_handle, 2000)
                                if wait_result == 258:
                                    terminate_process(owned_handle, 1)
                                    wait_result = wait_for_single_object(owned_handle, 2000)
                            finally:
                                handle_closed = bool(close_handle(owned_handle))
                                owned_handle = None
                        # The holder never unlocks/unwinds: kernel lease release means it exited.
                        cleanup_deadline = time.monotonic() + 20
                        while not self._holder_lease_available(lease):
                            if time.monotonic() >= cleanup_deadline:
                                self.fail("owned holder did not release its process-lifetime lease")
                            time.sleep(0.01)
                        self.assertEqual(wait_result, 0)
                        self.assertTrue(handle_closed)

    def test_timeout_stops_the_actual_interpreter_behind_a_venv_launcher(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / "holder-lease").write_bytes(b"0")
            with (root / "holder-lease").open("r+b", buffering=0) as lease:
                try:
                    with self.assertRaisesRegex(
                        _NativeCommandFailure, "execution time budget"
                    ) as failure:
                        _run_native_command(
                            [sys.executable, "-S", "-c", self._HOLDER_SOURCE],
                            working_directory=root,
                            timeout_seconds=2,
                            cleanup_seconds=0.5,
                            maximum_output_bytes=1024,
                        )
                    self.assertIsNotNone(failure.exception.process.poll())
                    self.assertTrue((root / "holder-ready").is_file())
                    self.assertTrue(
                        self._holder_lease_available(lease),
                        "actual interpreter must exit before its launcher timeout returns",
                    )
                finally:
                    (root / "release-holder").touch()
                    cleanup_deadline = time.monotonic() + 20
                    while not self._holder_lease_available(lease):
                        if time.monotonic() >= cleanup_deadline:
                            self.fail("actual interpreter outlived bounded fixture cleanup")
                        time.sleep(0.01)

    def test_invalid_time_budgets_refuse_before_launch(self) -> None:
        for budget in (0, -1, float("nan"), float("inf")):
            with self.subTest(budget=budget), patch("subprocess.Popen") as started:
                with self.assertRaisesRegex(ValueError, "positive and finite"):
                    _run_native_command([sys.executable], timeout_seconds=budget)
                started.assert_not_called()


class CallCompatibilityTests(unittest.TestCase):
    """Preserve public call forms while implementation bindings stay descriptive."""

    def test_public_signature_metadata_preserves_the_legacy_contract(self) -> None:
        main_signature = inspect.signature(main, eval_str=False)
        self.assertEqual(str(main_signature), "(argv: 'Sequence[str] | None' = None) -> 'int'")
        self.assertEqual(tuple(main_signature.parameters), ("argv",))
        self.assertIsNone(main_signature.parameters["argv"].default)
        query_signature = inspect.signature(run_git_query, eval_str=False)
        self.assertEqual(
            str(query_signature),
            "".join(
                (
                    "(program: 'Path', trusted_root: 'Path', args: 'list[str]', *, ",
                    "index: 'Path | None' = None, accepted_exits: 'tuple[int, ...]' = (0,), ",
                    "reject_stderr: 'bool' = False, receive_stdout: 'Callable[[bytes], ",
                    "None] | None' = None) -> 'bytes'",
                )
            ),
        )
        self.assertEqual(
            tuple(query_signature.parameters),
            (
                "program",
                "trusted_root",
                "args",
                "index",
                "accepted_exits",
                "reject_stderr",
                "receive_stdout",
            ),
        )
        self.assertEqual(
            query_signature.parameters["args"].kind, inspect.Parameter.POSITIONAL_OR_KEYWORD
        )
        for name, expected in (
            ("index", None),
            ("accepted_exits", (0,)),
            ("reject_stderr", False),
            ("receive_stdout", None),
        ):
            with self.subTest(parameter=name):
                self.assertEqual(query_signature.parameters[name].default, expected)
                self.assertEqual(
                    query_signature.parameters[name].kind, inspect.Parameter.KEYWORD_ONLY
                )
        file_signature = inspect.signature(check_files, eval_str=False)
        self.assertEqual(
            str(file_signature),
            "".join(
                (
                    "(arguments: 'Sequence[str]', trusted_root: 'Path', *, scan: '_ScanFile', ",
                    "display: '_PathDisplay', stdout: 'TextIO', stderr: 'TextIO') -> 'int'",
                )
            ),
        )
        self.assertEqual(
            tuple(file_signature.parameters),
            ("arguments", "trusted_root", "scan", "display", "stdout", "stderr"),
        )
        for name in ("scan", "display", "stdout", "stderr"):
            with self.subTest(parameter=name):
                self.assertEqual(
                    file_signature.parameters[name].kind, inspect.Parameter.KEYWORD_ONLY
                )
                self.assertIs(file_signature.parameters[name].default, inspect.Parameter.empty)

    def test_main_preserves_defaults_legacy_keywords_and_runtime_values(self) -> None:
        sentinel = object()
        invoke_main: Callable[..., int] = main
        cases: list[tuple[str, tuple[object, ...], dict[str, object], object]] = [
            ("omitted", (), {}, ["default.md"]),
            ("positional none", (None,), {}, ["default.md"]),
            ("keyword none", (), {"argv": None}, ["default.md"]),
            ("positional empty", ([],), {}, []),
            ("keyword empty", (), {"argv": []}, []),
            ("runtime permissiveness", (sentinel,), {}, sentinel),
        ]
        for label, positional_arguments, keyword_arguments, expected in cases:
            with (
                self.subTest(case=label),
                patch(
                    "check_invisible_characters.load_unicode_policy", return_value=object()
                ) as loader,
                patch("check_invisible_characters.check_files", return_value=19) as dispatch,
                patch.object(sys, "argv", ["checker", "default.md"]),
                patch.object(sys, "stdout", io.StringIO()),
                patch.object(sys, "stderr", io.StringIO()),
            ):
                self.assertEqual(invoke_main(*positional_arguments, **keyword_arguments), 19)
                loader.assert_called_once_with()
                dispatch.assert_called_once()
                self.assertEqual(dispatch.call_args.args[0], expected)

    def test_query_preserves_legacy_calls_and_option_values(self) -> None:
        invoke_query: Callable[..., bytes] = run_git_query
        program, trusted_root = Path(sys.executable), Path.cwd()
        command = ["-S", "-c", "import sys;sys.stdout.buffer.write(b'output')"]
        for label, positional_arguments, keyword_arguments in (
            ("positional", (program, trusted_root, command), {}),
            ("keyword", (), {"program": program, "trusted_root": trusted_root, "args": command}),
            ("mixed", (program,), {"trusted_root": trusted_root, "args": command}),
            ("runtime tuple", (program, trusted_root, tuple(command)), {}),
        ):
            with self.subTest(case=label):
                self.assertEqual(
                    invoke_query(*positional_arguments, **keyword_arguments), b"output"
                )
        selected_index = trusted_root / "controlled-index"
        with patch(
            "markdown_git_query.git_environment", wraps=git_environment
        ) as environment_builder:
            self.assertEqual(
                invoke_query(
                    program, trusted_root, args=command, index=selected_index, receive_stdout=None
                ),
                b"output",
            )
            environment_builder.assert_called_once_with(selected_index)
        self.assertEqual(
            invoke_query(
                program,
                trusted_root,
                args=[*command[:-1], command[-1] + ";sys.exit(7)"],
                accepted_exits=(7,),
            ),
            b"output",
        )
        with self.assertRaisesRegex(MarkdownGitError, "diagnostic: notice"):
            invoke_query(
                program,
                trusted_root,
                args=[*command[:-1], command[-1] + ";sys.stderr.write('notice')"],
                reject_stderr=True,
            )
        received: list[bytes] = []
        self.assertEqual(
            invoke_query(program, trusted_root, args=command, receive_stdout=received.append), b""
        )
        self.assertEqual(b"".join(received), b"output")

    def test_required_stream_keywords_preserve_runtime_permissiveness(self) -> None:
        invoke_files: Callable[..., int] = check_files
        for stream_is_none in (False, True):
            output_stream, error_stream = io.StringIO(), io.StringIO()
            with (
                self.subTest(stream_is_none=stream_is_none),
                patch.object(sys, "stdout", output_stream),
                patch.object(sys, "stderr", error_stream),
            ):
                result = invoke_files(
                    [],
                    Path("trusted-root"),
                    scan=None,
                    display=None,
                    stdout=None if stream_is_none else output_stream,
                    stderr=None if stream_is_none else error_stream,
                )
                self.assertEqual(result, 1)
                self.assertEqual(
                    invoke_files(
                        arguments=[],
                        trusted_root=Path("trusted-root"),
                        scan=None,
                        display=None,
                        stdout=None if stream_is_none else output_stream,
                        stderr=None if stream_is_none else error_stream,
                    ),
                    1,
                )
                self.assertIn(
                    "require at least one filename",
                    output_stream.getvalue() + error_stream.getvalue(),
                )

    def test_invalid_bindings_fail_before_work(self) -> None:
        invoke_main: Callable[..., object] = main
        invoke_query: Callable[..., object] = run_git_query
        invoke_files: Callable[..., object] = check_files
        root = Path("trusted-root")
        file_keywords: dict[str, object] = {
            "scan": None,
            "display": None,
            "stdout": io.StringIO(),
            "stderr": io.StringIO(),
        }
        cases: list[tuple[str, Callable[..., object], tuple[object, ...], dict[str, object]]] = [
            ("main duplicate", invoke_main, (None,), {"argv": None}),
            ("main excess positional", invoke_main, (None, None), {}),
            ("main new name", invoke_main, (), {"argument_values": []}),
            ("main unknown", invoke_main, (), {"unknown": None}),
            ("query missing", invoke_query, (root, root), {}),
            ("query excess positional", invoke_query, (root, root, [], []), {}),
            ("query duplicate", invoke_query, (root, root, []), {"args": []}),
            ("query new name", invoke_query, (root, root), {"command_arguments": []}),
            ("query missing root", invoke_query, (root,), {"args": []}),
            ("query unknown", invoke_query, (root, root, []), {"unknown": None}),
            ("files missing streams", invoke_files, ([], root), {"scan": None, "display": None}),
            (
                "files missing stdout",
                invoke_files,
                ([], root),
                {name: value for name, value in file_keywords.items() if name != "stdout"},
            ),
            (
                "files missing stderr",
                invoke_files,
                ([], root),
                {name: value for name, value in file_keywords.items() if name != "stderr"},
            ),
            ("files excess positional", invoke_files, ([], root, None), file_keywords),
            ("files duplicate", invoke_files, ([], root), {**file_keywords, "arguments": []}),
            ("files new name", invoke_files, ([], root), {**file_keywords, "output_stream": None}),
            (
                "files missing scan",
                invoke_files,
                ([], root),
                {name: value for name, value in file_keywords.items() if name != "scan"},
            ),
            (
                "files missing display",
                invoke_files,
                ([], root),
                {name: value for name, value in file_keywords.items() if name != "display"},
            ),
            ("files unknown", invoke_files, ([], root), {**file_keywords, "unknown": None}),
            (
                "files error alias",
                invoke_files,
                ([], root),
                {**file_keywords, "error_stream": None},
            ),
        ]
        for label, function, positional_arguments, keyword_arguments in cases:
            with (
                self.subTest(case=label),
                patch(
                    "check_invisible_characters.load_unicode_policy",
                    side_effect=AssertionError("detector work began"),
                ) as loader,
                patch(
                    "markdown_git_query.git_environment",
                    side_effect=AssertionError("query work began"),
                ) as environment_builder,
                patch(
                    "markdown_git_query.subprocess.Popen",
                    side_effect=AssertionError("process work began"),
                ) as process_factory,
                patch.object(
                    Path, "cwd", side_effect=AssertionError("file work began")
                ) as current_directory,
                patch.object(sys, "stdout", io.StringIO()),
                patch.object(sys, "stderr", io.StringIO()),
            ):
                with self.assertRaises(TypeError):
                    function(*positional_arguments, **keyword_arguments)
                loader.assert_not_called()
                environment_builder.assert_not_called()
                process_factory.assert_not_called()
                current_directory.assert_not_called()


class ContentPolicyTests(unittest.TestCase):
    """Verify character classes, exceptions, coordinates, and diagnostics."""

    policy: ClassVar[UnicodePolicy]

    @classmethod
    def setUpClass(cls) -> None:
        cls.policy = load_unicode_policy()

    def test_pinned_tables_have_exact_membership(self) -> None:
        tree = ast.parse((SCRIPTS / "invisible_unicode_data.py").read_text(encoding="utf-8"))
        table = {
            node.targets[0].id: ast.literal_eval(node.value)
            for node in tree.body
            if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
        }
        expected = {
            point
            for lower, upper in table["DEFAULT_IGNORABLE_RANGES"]
            for point in range(lower, upper + 1)
        }
        self.assertEqual(table["UNICODE_VERSION"], "17.0.0")
        self.assertEqual(table["EMOJI_VERSION"], "17.0")
        self.assertEqual(len(expected), 4174)
        for point in expected:
            self.assertTrue(self.policy.is_default_ignorable(point), f"U+{point:04X}")
        for lower, upper in table["DEFAULT_IGNORABLE_RANGES"]:
            self.assertEqual(self.policy.is_default_ignorable(lower - 1), lower - 1 in expected)
            self.assertEqual(self.policy.is_default_ignorable(upper + 1), upper + 1 in expected)
        self.assertEqual(len(self.policy.emoji_bases), 207)
        self.assertEqual(self.policy.emoji_bases, frozenset(table["BASIC_EMOJI_FE0F_BASES"]))
        # This digest comes from an independent extraction of the two pinned
        # official source files, not from the production policy or generator.
        canonical = (
            "".join(
                f"{first:04X}..{last:04X}\n" for first, last in table["DEFAULT_IGNORABLE_RANGES"]
            )
            + "FE0F\n"
            + "".join(f"{point:04X}\n" for point in table["BASIC_EMOJI_FE0F_BASES"])
        )
        self.assertEqual(
            hashlib.sha256(canonical.encode("ascii")).hexdigest(),
            "8cf3f6b6acc91607816fb845d8787c61b32e80733bc3ad987bf6dbaee3ad2062",
        )

    def test_prohibited_category_and_property_controls(self) -> None:
        points = (
            0x202E,
            0x200B,
            0x0007,
            0xE000,
            0xF0000,
            0x2028,
            0x2029,
            0x0000,
            0x001B,
            0x0085,
            0x009B,
            0x200D,
            0xE0067,
            0xFEFF,
            0xFE0E,
            0xE0100,
            0x3164,
            0x2065,
        )
        for point in points:
            with self.subTest(point=f"U+{point:04X}"):
                character = chr(point)
                [finding] = iter_findings("X" + character + "Y", self.policy)
                self.assertEqual(
                    (finding.character, finding.line, finding.column), (character, 1, 2)
                )
                self.assertEqual(finding.category, unicodedata.category(character))
        # Cf outside Default_Ignorable_Code_Point and a property-only unassigned
        # point distinguish the two independent rejection rules.
        category_findings = list(iter_findings("\u0600", self.policy))
        property_findings = list(iter_findings("\u2065", self.policy))
        self.assertEqual(len(category_findings), 1)
        self.assertEqual(len(property_findings), 1)
        category_only = category_findings[0]
        property_only = property_findings[0]
        self.assertFalse(category_only.property_only)
        self.assertTrue(property_only.property_only)

    def test_selectors_and_ordinary_markdown(self) -> None:
        accepted = (
            "",
            "\t\n\r",
            "caf\u00e9\u00a0e\u0301",
            "\U0001f600",
            "\u26a0\ufe0f",
            r"\u202E",
            "U+202E RIGHT-TO-LEFT OVERRIDE",
        )
        for value in accepted:
            with self.subTest(value=repr(value)):
                self.assertEqual(list(iter_findings(value, self.policy)), [])
        for value, column in (("\ufe0f", 1), ("\u26a0\ufe0f\ufe0f", 3), ("A\ufe0f", 2)):
            with self.subTest(value=repr(value)):
                observed = [
                    (finding.character, finding.column)
                    for finding in iter_findings(value, self.policy)
                ]
                self.assertEqual(observed, [("\ufe0f", column)])
        for base in self.policy.emoji_bases:
            self.assertEqual(list(iter_findings(chr(base) + "\ufe0f", self.policy)), [])

    def test_line_endings_and_code_point_columns(self) -> None:
        text = "X\r\n\U0001f600\u2028\u200b\u0085\u200b\v\u200b\rZ\n\u200b"
        observed = [(finding.line, finding.column) for finding in iter_findings(text, self.policy)]
        self.assertEqual(observed, [(2, 2), (2, 3), (2, 4), (2, 5), (2, 6), (2, 7), (4, 1)])

    def test_diagnostic_display_and_bom_location(self) -> None:
        lines = list(
            scan_bytes("\ufeffX\ufeff\u2065".encode("utf-8"), "A\n\u0600\u2065.md", self.policy)
        )
        self.assertEqual(len(lines), 3)
        self.assertTrue(
            lines[0].startswith(
                r"A\u000A\u0600\u2065.md:1:1: invisible character U+FEFF ZERO WIDTH NO-BREAK SPACE (Unicode category Cf);"
            )
        )
        self.assertIn("UTF-8 without a byte order mark", lines[0])
        self.assertNotIn("UTF-8 without a byte order mark", lines[1])
        self.assertIn(
            "U+2065 (Unicode category Cn, no character name); Rejected by Default_Ignorable_Code_Point.",
            lines[2],
        )
        self.assertTrue(all(line.endswith("see that rule for details.") for line in lines))
        self.assertEqual(escape_filename("A\\B\U000e0100.md", self.policy), r"A\\B\U000E0100.md")

    def test_utf8_decoder_reports_first_zero_based_byte(self) -> None:
        for sample in (b"AB\xffX", b"AB\xed\xa0\x80X"):
            self.assertEqual(
                list(scan_bytes(sample, "A.md", self.policy)),
                (
                    ["A.md: invalid UTF-8 at byte offset 2: invalid continuation byte"]
                    if sample[2] == 0xED
                    else ["A.md: invalid UTF-8 at byte offset 2: invalid start byte"]
                ),
            )


class InitialResolutionTests(unittest.TestCase):
    """Check lexical and initial-status rules independently of file acquisition."""

    def test_literal_input_keeps_leading_hyphen(self) -> None:
        with TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory).resolve()
            file = root / "-readme.md"
            file.write_bytes(b"ordinary text\n")
            checked = resolve_input("-readme.md", root)
            self.assertEqual(checked.parts, ("-readme.md",))
            self.assertEqual(checked.resolved, file)
            self.assertEqual(checked.status.st_size, len(b"ordinary text\n"))

    def test_lexical_refusal_precedes_filesystem_status(self) -> None:
        cases = {"": "empty filename", "../note.md": "parent traversal", "note.md/": "regular file"}
        if os.name == "nt":
            cases.update(
                {
                    r"\note.md": "rooted paths",
                    "C:docs/note.md": "drive-qualified paths",
                    "docs/D:/note.md": "drive-qualified components",
                    "notes/outline.md:alternate": "Windows-reserved name",
                    "docs/NUL.md": "Windows-reserved name",
                    "docs/spelling.": "Windows-reserved name",
                }
            )
        else:
            cases["/note.md"] = "absolute paths"
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            note = root / "note.md"
            note.write_bytes(b"ordinary text\n")
            with patch("markdown_checked_files.os.lstat", wraps=os.lstat) as status_lookup_mock:
                self.assertEqual(resolve_input(note.name, root).resolved, note)
                status_lookup_mock.assert_any_call(note)
                status_lookup_mock.reset_mock()
                for argument, reason in cases.items():
                    with (
                        self.subTest(argument=argument),
                        self.assertRaisesRegex(InputPathError, reason),
                    ):
                        resolve_input(argument, root)
                status_lookup_mock.assert_not_called()

    @unittest.skipIf(os.name == "nt", "these literal filenames require POSIX path syntax")
    def test_posix_addressable_names(self) -> None:
        with TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory).resolve()
            for name in ("report:archive.md", "report.", "report "):
                with self.subTest(name=name):
                    (root / name).write_bytes(b"ordinary text\n")
                    self.assertEqual(resolve_input(name, root).resolved.name, name)

    def test_status_classification_is_confined_to_lstat(self) -> None:
        with TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory).resolve()
            file = root / "ordinary.md"
            file.write_bytes(b"ordinary text\n")
            for reason in (
                FileNotFoundError(),
                NotADirectoryError(),
                ValueError(),
                OSError(errno.ELOOP, "link loop"),
                OSError(errno.ENAMETOOLONG, "long name"),
            ):
                with (
                    self.subTest(reason=type(reason).__name__),
                    patch("markdown_checked_files.os.lstat", side_effect=reason),
                    self.assertRaisesRegex(InputPathError, "no filesystem entry"),
                ):
                    resolve_input(file.name, root)
            access_refused = PermissionError(errno.EACCES, "access not available")
            with patch("markdown_checked_files.os.lstat", side_effect=access_refused):
                with self.assertRaises(PermissionError) as exception_context:
                    resolve_input(file.name, root)
                self.assertIs(exception_context.exception, access_refused)
            with (
                patch.object(Path, "resolve", side_effect=ValueError("post-status failure")),
                self.assertRaisesRegex(ValueError, "post-status failure"),
            ):
                resolve_input(file.name, root)

            class InvalidWindowsNameError(OSError):
                winerror = 123

            invalid_windows_name = InvalidWindowsNameError(errno.EINVAL, "invalid native name")
            with (
                patch("markdown_checked_files.os.lstat", side_effect=invalid_windows_name),
                self.assertRaisesRegex(InputPathError, "no filesystem entry"),
            ):
                resolve_input(file.name, root)
            for later in (
                FileNotFoundError("later lookup"),
                PermissionError(errno.EACCES, "later"),
            ):
                with (
                    self.subTest(later=type(later).__name__),
                    patch.object(Path, "is_junction", side_effect=later),
                    self.assertRaises(type(later)) as raised,
                ):
                    resolve_input(file.name, root)
                self.assertIs(raised.exception, later)

    def test_resolved_containment_is_checked_separately(self) -> None:
        with TemporaryDirectory() as temporary_directory:
            parent = Path(temporary_directory).resolve()
            root = parent / "checkout"
            root.mkdir()
            (root / "ordinary.md").write_bytes(b"ordinary text\n")
            resolved_elsewhere = parent / "separate.md"
            with (
                patch.object(Path, "resolve", return_value=resolved_elsewhere),
                self.assertRaisesRegex(InputPathError, "outside the trusted repository root"),
            ):
                resolve_input("ordinary.md", root)

    def test_windows_name_families_fail_before_any_status_lookup(self) -> None:
        # Controlled Windows lexical checks run on every host; native file and
        # junction acquisition is qualified separately on Windows.
        cases = (
            ("C:docs/a.md", "drive-qualified paths"),
            (r"C:\docs\a.md", "drive-qualified paths"),
            (r"\\server\share\a.md", "drive-qualified paths"),
            ("docs/D:/a.md", "drive-qualified components"),
            ("docs/D:a.md", "drive-qualified components"),
            (r"\docs\a.md", "rooted paths"),
            ("docs/a.md:stream", "Windows-reserved name"),
            ("docs/name:part.md", "Windows-reserved name"),
            ("docs/COM1.md", "Windows-reserved name"),
            ("docs/NUL.md", "Windows-reserved name"),
            ("docs/name.", "Windows-reserved name"),
            ("docs/name ", "Windows-reserved name"),
        )
        root = Path.cwd()
        with patch("markdown_checked_files.os") as controlled:
            controlled.name = "nt"
            for argument, reason in cases:
                with (
                    self.subTest(argument=argument),
                    self.assertRaisesRegex(InputPathError, reason),
                ):
                    resolve_input(argument, root)
            controlled.lstat.assert_not_called()
        with (
            patch("markdown_checked_files.os") as controlled,
            patch("markdown_checked_files.ntpath.isreserved", return_value=False),
        ):
            controlled.name = "nt"
            with self.assertRaisesRegex(InputPathError, "Windows-reserved name"):
                resolve_input("docs/name:stream.md", root)
            controlled.lstat.assert_not_called()

    @unittest.skipIf(os.name == "nt", "native FIFO inputs require POSIX")
    def test_fifo_refused_before_acquisition(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            make_fifo = getattr(os, "mkfifo", None)
            if not callable(make_fifo):
                self.skipTest("Native FIFO creation is unavailable")
            make_fifo(root / "pipe.md")
            with self.assertRaisesRegex(InputPathError, "regular file"):
                resolve_input("pipe.md", root)


class OpenedFileTests(unittest.TestCase):
    """Exercise the actual no-follow regular-file reader on the receiving platform."""

    def test_open_checked_nested_file(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            directory = root / "docs"
            directory.mkdir()
            content = b"ordinary Markdown\n"
            file = directory / "note-\U0001f600.md"
            file.write_bytes(content)
            checked = resolve_input(f"docs/{file.name}", root)
            with open_checked_file(root, checked) as reader:
                self.assertEqual(reader.read(), content)
            self.assertTrue(reader.closed)

    def test_acquisition_rejects_another_regular_file(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            addressed = root / "note.md"
            addressed.write_bytes(b"first ordinary note\n")
            checked = resolve_input(addressed.name, root)
            addressed.rename(root / "earlier.md")
            addressed.write_bytes(b"other ordinary note\n")
            with (
                self.assertRaisesRegex(InputPathError, "file changed"),
                open_checked_file(root, checked),
            ):
                self.fail("replacement was returned as the selected file")

    def test_native_file_and_directory_symlinks_are_refused_without_target_reads(self) -> None:
        with TemporaryDirectory() as temporary:
            parent = Path(temporary).resolve()
            root = parent / "checkout"
            root.mkdir()
            for outside in (False, True):
                target = (parent if outside else root) / ("external" if outside else "internal")
                target.mkdir()
                content = b"unchanged target bytes\n"
                (target / "note.md").write_bytes(content)
                for directory in (False, True):
                    name = f"link-{outside}-{directory}"
                    link = root / name
                    try:
                        link.symlink_to(
                            target if directory else target / "note.md",
                            target_is_directory=directory,
                        )
                    except OSError as error:
                        if getattr(error, "winerror", None) == 1314 or error.errno in {
                            errno.EPERM,
                            errno.EACCES,
                            errno.ENOTSUP,
                        }:
                            self.skipTest(
                                f"Native symlink creation unavailable ({type(error).__name__})"
                            )
                        raise
                    self.assertTrue(link.is_symlink())
                    try:
                        with (
                            self.subTest(outside=outside, directory=directory),
                            self.assertRaisesRegex(
                                InputPathError, "symbolic links and junctions"
                            ) as raised,
                        ):
                            resolve_input(name + ("/note.md" if directory else ""), root)
                        self.assertEqual(raised.exception.component, name)
                    finally:
                        link.unlink()
                    self.assertEqual((target / "note.md").read_bytes(), content)

    @unittest.skipUnless(os.name == "nt", "native junctions require Windows")
    def test_native_junctions_are_verified_and_removed_without_touching_targets(self) -> None:
        with TemporaryDirectory() as temporary:
            parent = Path(temporary).resolve()
            root = parent / "checkout"
            root.mkdir()
            for outside in (False, True):
                target = (parent if outside else root) / ("external" if outside else "internal")
                target.mkdir()
                content = b"unchanged junction target\n"
                (target / "note.md").write_bytes(content)
                junction = root / "junction"
                result = _run_native_command(
                    [
                        str(Path(os.environ["SystemRoot"]) / "System32" / "cmd.exe"),
                        "/d",
                        "/c",
                        "mklink",
                        "/J",
                        str(junction),
                        str(target),
                    ],
                    discard_standard_input=True,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(junction.is_junction(), "fixture must be a real native junction")
                try:
                    with (
                        self.subTest(outside=outside),
                        self.assertRaisesRegex(
                            InputPathError, "symbolic links and junctions"
                        ) as raised,
                    ):
                        resolve_input("junction/note.md", root)
                    self.assertEqual(raised.exception.component, "junction")
                finally:
                    junction.rmdir()
                self.assertTrue(target.is_dir())
                self.assertEqual((target / "note.md").read_bytes(), content)

    @unittest.skipIf(os.name == "nt", "descriptor-relative POSIX flags require POSIX")
    def test_missing_no_follow_flags_fail_before_any_open(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / "note.md").write_bytes(b"ordinary\n")
            checked = resolve_input("note.md", root)
            with open_checked_file(root, checked) as reader:
                self.assertEqual(reader.read(), b"ordinary\n")
            for flag in ("O_DIRECTORY", "O_NOFOLLOW", "O_NONBLOCK"):
                with (
                    self.subTest(flag=flag),
                    patch.object(os, flag, None),
                    patch("markdown_checked_files.os.open") as opened,
                    self.assertRaisesRegex(
                        InputPathError, "no-follow file acquisition is unavailable"
                    ),
                    open_checked_file(root, checked),
                ):
                    self.fail("a missing required flag returned a content reader")
                opened.assert_not_called()


class GitRecordTests(unittest.TestCase):
    """Check complete typed inventories without normalizing the recorded names."""

    def test_staged_records_retain_names_and_all_stages(self) -> None:
        object_identifier = b"1" * 40
        name = b"notes/ordinary\tline\nname.md"
        data = (
            b"120000 "
            + object_identifier
            + b" 2\t"
            + name
            + b"\0"
            + b"100644 "
            + object_identifier
            + b" 1\t"
            + name
            + b"\0"
            + b"100755 "
            + b"2" * 64
            + b" 0\tother.md\0"
        )
        result = _parse_index_entries(data)
        self.assertEqual(list(result), [name, b"other.md"])
        self.assertEqual([entry.stage for entry in result[name]], [2, 1])
        self.assertEqual([entry.is_symlink for entry in result[name]], [True, False])
        self.assertEqual(result[b"other.md"][0].object_id, b"2" * 64)

    def test_index_rejects_partial_and_invalid_records(self) -> None:
        object_identifier = b"1" * 40
        records = (
            b"100644 " + object_identifier + b" 0\tfile.md",
            b"100644 " + object_identifier + b" 0\t\0",
            b"100644 " + object_identifier + b" 4\tfile.md\0",
            b"100644 " + b"z" * 40 + b" 0\tfile.md\0",
        )
        for record in records:
            with self.subTest(record=record), self.assertRaises(MarkdownGitError):
                _parse_index_entries(record)
        self.assertEqual(_parse_index_entries(b""), {})

    def test_streamed_index_keeps_matching_stages_and_validates_unselected_records(self) -> None:
        object_identifier = b"1" * 40
        first = b"120000 " + object_identifier + b" 1\tmatch.md\0"
        second = b"100644 " + object_identifier + b" 2\tmatch.md\0"
        unrelated = b"100644 " + object_identifier + b" 0\tother.md\0"

        collector = IndexEntryCollector(lambda name: name == b"match.md")
        collector.receive(first[:-1])
        collector.receive(first[-1:] + unrelated + second[:5])
        collector.receive(second[5:])
        self.assertEqual(
            collector.finish(),
            {
                b"match.md": [
                    IndexEntry(b"120000", object_identifier, 1),
                    IndexEntry(b"100644", object_identifier, 2),
                ]
            },
        )
        for suffix in (b"invalid\tother.md\0", unrelated[:-1]):
            with self.subTest(suffix=suffix):
                collector = IndexEntryCollector(lambda name: name == b"match.md")
                collector.receive(first + second)
                with self.assertRaisesRegex(MarkdownGitError, "malformed|unterminated"):
                    collector.receive(suffix)
                    collector.finish()

    def test_streamed_index_enforces_record_and_retained_selection_limits(self) -> None:
        record = b"100644 " + b"1" * 40 + b" 0\tfile.md\0"
        with patch("markdown_git_records.INDEX_RECORD_LIMIT", len(record) - 1):
            accepted = IndexEntryCollector(lambda _: True)
            accepted.receive(record)
            self.assertEqual(list(accepted.finish()), [b"file.md"])
            for extra in (b"", b"\0"):
                with self.subTest(extra=extra):
                    rejected = IndexEntryCollector(lambda _: False)
                    with self.assertRaisesRegex(MarkdownGitError, "record limit"):
                        rejected.receive(record[:-1] + b"x" + extra)
        with patch("markdown_git_records.INDEX_SELECTION_LIMIT", len(record)):
            selected = IndexEntryCollector(lambda _: True)
            selected.receive(record)
            self.assertEqual(len(selected.finish()[b"file.md"]), 1)
            with self.assertRaisesRegex(MarkdownGitError, "selection limit"):
                selected.receive(record)
            unselected = IndexEntryCollector(lambda _: False)
            unselected.receive(record + record)
            self.assertEqual(unselected.finish(), {})

    def test_type_changes_remain_visible_after_unmerged_status(self) -> None:
        self.assertEqual(
            parse_worktree_status(b"U\0file.md\0T\0file.md\0M\0other.md\0"),
            {b"file.md": [b"U", b"T"], b"other.md": [b"M"]},
        )
        for record in (b"T\0", b"T\0\0", b"M\0file.md", b"R100\0old.md\0new.md\0"):
            with self.subTest(record=record), self.assertRaises(MarkdownGitError):
                parse_worktree_status(record)
        self.assertEqual(parse_worktree_status(b""), {})

    def test_top_level_decode_preserves_one_delimiter_and_real_causes(self) -> None:
        for raw, fragment, advice in (
            (b"", "empty path", False),
            (b"relative/root\n", "relative path", True),
            (b"/root\0extra\n", "NUL", True),
        ):
            with self.subTest(raw=raw), self.assertRaises(MarkdownGitError) as raised:
                decode_git_absolute_path(raw, purpose="top-level discovery", top_level=True)
            self.assertIn(fragment, str(raised.exception))
            self.assertEqual("so check the git program on PATH" in str(raised.exception), advice)
        if os.name == "nt":
            with self.assertRaisesRegex(
                MarkdownGitError, "byte offset 3.*so check the git program"
            ):
                decode_git_absolute_path(
                    b"C:/\xff\n", purpose="top-level discovery", top_level=True
                )
        else:
            self.assertEqual(
                str(decode_git_absolute_path(b"/root\r\n\n", purpose="top-level discovery")),
                "/root\r\n",
            )

    def test_fsmonitor_override_has_an_independent_exact_value_control(self) -> None:
        root, program = Path.cwd(), Path(sys.executable)
        for version, selected in (
            (b"git version 2.56.1.windows.2\n", "false"),
            (b"git version 2.35.9\n", ""),
            (b"unrecognized version\n", ""),
            (b"git version 2.56.1\nextra output\n", ""),
        ):
            with self.subTest(version=version):
                with patch(
                    "markdown_git_query.run_git_query",
                    side_effect=[version, selected.encode() + b"\0"],
                ) as query:
                    expected = ["-c", f"core.fsmonitor={selected}"]
                    self.assertEqual(safe_index_prefix(program, root), expected)
                self.assertEqual(
                    query.call_args_list[1].args[2],
                    [*expected, "config", "-z", "--get", "core.fsmonitor"],
                )
                with (
                    patch("markdown_git_query.run_git_query", side_effect=[version, b"wrong\0"]),
                    self.assertRaisesRegex(MarkdownGitError, "verify.*fsmonitor"),
                ):
                    safe_index_prefix(program, root)

    def test_query_environment_discards_foreign_selectors_and_keeps_checked_index(self) -> None:
        with patch.dict(
            os.environ,
            {
                "GIT_DIR": "foreign",
                "GIT_WORK_TREE": "foreign",
                "GIT_INDEX_FILE": "foreign",
                "GIT_CONFIG_COUNT": "1",
                "GIT_ICASE_PATHSPECS": "1",
            },
        ):
            selected = Path.cwd() / "index"
            environment = git_environment(selected)
        self.assertEqual(environment["GIT_INDEX_FILE"], str(selected))
        self.assertEqual(environment["GIT_LITERAL_PATHSPECS"], "1")
        self.assertEqual(environment["GIT_OPTIONAL_LOCKS"], "0")
        self.assertNotIn("GIT_DIR", environment)
        self.assertNotIn("GIT_WORK_TREE", environment)
        self.assertNotIn("GIT_CONFIG_COUNT", environment)
        self.assertNotIn("GIT_ICASE_PATHSPECS", environment)

    def test_checked_index_names_types_and_direct_directory_identity(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            git_directory = root / "git-directory"
            git_directory.mkdir()
            for name in ("index", "index.lock", "next-index-123.lock"):
                selected = git_directory / name
                selected.write_bytes(b"fixture bytes")
                with self.subTest(name=name), patch.object(Path, "open") as reader:
                    self.assertEqual(
                        choose_inherited_index(f"git-directory/{name}", root, git_directory),
                        selected,
                    )
                reader.assert_not_called()
            for name in ("arbitrary-index", "next-index-x.lock"):
                (git_directory / name).write_bytes(b"fixture bytes")
                self.assertIsNone(
                    choose_inherited_index(str(git_directory / name), root, git_directory)
                )
            (git_directory / "next-index-124.lock").mkdir()
            self.assertIsNone(
                choose_inherited_index(
                    str(git_directory / "next-index-124.lock"), root, git_directory
                )
            )
            (root / "index").write_bytes(b"foreign index bytes")
            self.assertIsNone(choose_inherited_index(str(root / "index"), root, git_directory))

    def test_native_query_stream_status_and_time_bounds(self) -> None:
        program, root = Path(sys.executable), Path.cwd()
        self.assertEqual(
            run_git_query(
                program,
                root,
                ["-S", "-c", "import sys;sys.stdout.buffer.write(sys.stdin.buffer.read()+b'ok')"],
            ),
            b"ok",
        )
        for stream in (1, 2):
            with (
                self.subTest(stream=stream),
                patch("markdown_git_query.GIT_OUTPUT_LIMIT", 1024),
                self.assertRaisesRegex(MarkdownGitError, "per-stream limit"),
            ):
                run_git_query(
                    program, root, ["-S", "-c", f"import os;os.write({stream},b'x'*4096)"]
                )
        with (
            patch("markdown_git_query.GIT_TIMEOUT_SECONDS", 0.2),
            self.assertRaisesRegex(MarkdownGitError, "timed out"),
        ):
            run_git_query(program, root, ["-S", "-c", "import time;time.sleep(2)"])
        with self.assertRaisesRegex(MarkdownGitError, "status 7.*native reason"):
            run_git_query(
                program,
                root,
                ["-S", "-c", "import sys;sys.stderr.write('native reason');sys.exit(7)"],
            )
        with self.assertRaisesRegex(MarkdownGitError, "diagnostic: warning"):
            run_git_query(
                program,
                root,
                ["-S", "-c", "import sys;sys.stderr.write('warning')"],
                reject_stderr=True,
            )

    def test_streamed_query_rejects_receiver_failures_and_failed_git(self) -> None:
        program, root = Path(sys.executable), Path.cwd()
        command = ["-S", "-c", "import sys;sys.stdout.buffer.write(b'output')"]
        received: list[bytes] = []
        result = run_git_query(program, root, command, receive_stdout=received.append)
        self.assertEqual((result, b"".join(received)), (b"", b"output"))

        def fail_receiver(_: bytes) -> None:
            raise ValueError("controlled receiver failure")

        with (
            patch("markdown_git_query.GIT_TIMEOUT_SECONDS", 5),
            self.assertRaisesRegex(MarkdownGitError, "receiver failed") as failure,
        ):
            run_git_query(
                program,
                root,
                [
                    "-S",
                    "-c",
                    (
                        "import sys,time;sys.stdout.buffer.write(b'x'*65536);"
                        "sys.stdout.flush();time.sleep(10)"
                    ),
                ],
                receive_stdout=fail_receiver,
            )
        self.assertIsInstance(failure.exception.__cause__, ValueError)
        with (
            patch("markdown_git_query.GIT_INDEX_OUTPUT_LIMIT", 5),
            self.assertRaisesRegex(MarkdownGitError, "ls-files exceeded"),
        ):
            run_git_query(program, root, command, receive_stdout=received.append)
        for suffix, message in (
            (";sys.exit(7)", "status 7"),
            (";sys.stderr.write('warning')", "diagnostic: warning"),
        ):
            with self.subTest(suffix=suffix), self.assertRaisesRegex(MarkdownGitError, message):
                run_git_query(
                    program,
                    root,
                    [*command[:-1], command[-1] + suffix],
                    receive_stdout=received.append,
                    reject_stderr=True,
                )

    def test_git_ownership_failure_reports_recovery_under_isolated_configuration(self) -> None:
        program, root = Path(sys.executable), Path.cwd()
        message = (
            "fatal: detected dubious ownership in repository at 'local-checkout'\n"
            "To add an exception, call:\n"
            "    git config --global --add safe.directory local-checkout\n"
        )
        with self.assertRaisesRegex(
            MarkdownGitError, "status 128 because of dubious ownership"
        ) as failure:
            run_git_query(
                program,
                root,
                ["-S", "-c", f"import sys;sys.stderr.write({message!r});sys.exit(128)"],
            )
        self.assertIn("disables global and system Git configuration", str(failure.exception))
        self.assertIn(
            "checkout Git accepts without a safe.directory exception", str(failure.exception)
        )
        self.assertNotIn("git config --global", str(failure.exception))

    def test_known_ownership_first_lines_preserve_safe_recovery(self) -> None:
        program, root = Path(sys.executable), Path.cwd()
        for first_line in (
            "fatal: detected dubious ownership in repository at 'local-checkout'",
            "fatal: unsafe repository ('local-checkout' is owned by someone else)",
            "fatal: detected dubious ownership in repository at 'quoted'checkout'",
            "fatal: unsafe repository ('quoted'checkout' is owned by someone else)",
        ):
            message = first_line + "\n    git config --global --add safe.directory local-checkout\n"
            with self.subTest(first_line=first_line):
                with self.assertRaises(MarkdownGitError) as failure:
                    run_git_query(
                        program,
                        root,
                        ["-S", "-c", f"import sys;sys.stderr.write({message!r});sys.exit(128)"],
                    )
                self.assertEqual(
                    str(failure.exception),
                    "Git exited with status 128 because of dubious ownership. "
                    "The checker disables global and system Git configuration. "
                    "Use a checkout Git accepts without a safe.directory exception.",
                )

    def test_other_ownership_like_diagnostics_keep_generic_failure(self) -> None:
        program, root = Path(sys.executable), Path.cwd()
        modern = "fatal: detected dubious ownership in repository at 'local-checkout'"
        for first_lines in (
            "fatal: detected dubious ownership but a different failure",
            modern + " trailing text",
            "notice: " + modern,
            "fatal: unrelated failure\n" + modern,
            "fatal: unsicheres Repository bei 'local-checkout'",
            "fatal: unsafe repository ('local-checkout' is owned by someone else",
            "fatal: detected dubious ownership in repository at ''",
        ):
            message = first_lines + "\ncontrolled final detail\n"
            with self.subTest(first_lines=first_lines):
                with self.assertRaises(MarkdownGitError) as failure:
                    run_git_query(
                        program,
                        root,
                        ["-S", "-c", f"import sys;sys.stderr.write({message!r});sys.exit(128)"],
                    )
                self.assertEqual(
                    str(failure.exception), "Git exited with status 128: controlled final detail"
                )

    def test_accepted_ownership_like_status_preserves_query_policy(self) -> None:
        program, root = Path(sys.executable), Path.cwd()
        for message in (
            "fatal: detected dubious ownership in repository at 'local-checkout'",
            "fatal: unsafe repository ('local-checkout' is owned by someone else)",
        ):
            for status in (0, 128):
                command = [
                    "-S",
                    "-c",
                    f"import sys;sys.stderr.write({message!r});sys.exit({status})",
                ]
                with self.subTest(message=message, status=status):
                    self.assertEqual(
                        run_git_query(program, root, command, accepted_exits=(status,)), b""
                    )
                    with self.assertRaises(MarkdownGitError) as failure:
                        run_git_query(
                            program,
                            root,
                            command,
                            accepted_exits=(status,),
                            reject_stderr=True,
                        )
                    self.assertEqual(
                        str(failure.exception),
                        "Git reported a diagnostic: " + message,
                    )


class OutputFailureTests(unittest.TestCase):
    """Keep findings-output failure terminal through checked cleanup and CLI exit."""

    def test_write_and_flush_failures_stop_after_checked_cleanup(self) -> None:
        marker = "controlled-private-marker"
        for phase in ("write", "flush"):
            for error in (
                BrokenPipeError(errno.EPIPE, "controlled output failure", marker),
                ValueError(marker),
            ):
                with self.subTest(phase=phase, error_type=type(error).__name__):
                    self._exercise_output_failure(phase, error, marker)

    def _exercise_output_failure(
        self, phase: str, error: OSError | ValueError, marker: str
    ) -> None:
        events: list[str] = []

        class FailingOutput(io.StringIO):
            def write(self, value: str) -> int:
                if phase == "write":
                    raise error
                return super().write(value)

            def flush(self) -> None:
                if phase == "flush":
                    raise error
                super().flush()

        class CheckedDiagnostic(io.StringIO):
            def write(self, value: str) -> int:
                if "closed" not in events:
                    raise AssertionError("diagnostic preceded checked cleanup")
                return super().write(value)

        @contextmanager
        def tracked_open(trusted_root: Path, checked: CheckedFile) -> Iterator[BinaryIO]:
            try:
                with open_checked_file(trusted_root, checked) as stream:
                    yield stream
            finally:
                events.append("closed")

        def scan(stream: BinaryIO, name: str) -> Iterator[str]:
            events.append("scan:" + name)
            yield "controlled finding"
            events.append("advanced after sink failure")
            yield "unexpected finding"

        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            for name in ("first.md", "second.md"):
                (root / name).write_bytes(b"ordinary text")
            output, errors = FailingOutput(), CheckedDiagnostic()
            io.StringIO.write(output, "prefix\n")
            with patch(
                "markdown_explicit_files.open_checked_file", side_effect=tracked_open
            ) as opened:
                code = check_files(
                    ["first.md", "second.md"],
                    root,
                    scan=scan,
                    display=lambda value: value,
                    stdout=output,
                    stderr=errors,
                )
            self.assertEqual(code, 1)
            self.assertEqual(events, ["scan:first.md", "closed"])
            self.assertEqual(opened.call_count, 1)
            self.assertFalse(output.closed)
            expected_output = "prefix\n"
            if phase == "flush":
                expected_output += "controlled finding\n"
            self.assertEqual(output.getvalue(), expected_output)
            reason = type(error).__name__
            if isinstance(error, OSError):
                reason += ": controlled output failure"
            self.assertEqual(errors.getvalue(), f"Unable to write findings: {reason}\n")
            self.assertNotIn(marker, errors.getvalue())

    def test_output_and_checked_close_failures_keep_both_safe_causes(self) -> None:
        marker = "controlled-private-marker"
        events: list[str] = []

        @contextmanager
        def fail_close(trusted_root: Path, checked: CheckedFile) -> Iterator[BinaryIO]:
            stream = io.BytesIO(b"ordinary text")
            try:
                yield stream
            finally:
                stream.close()
                events.append("closed")
                raise PermissionError(errno.EACCES, "controlled close failure", marker)

        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            for name in ("first.md", "second.md"):
                (root / name).write_bytes(b"ordinary text")
            output, errors = io.StringIO(), io.StringIO()
            output.close()
            with patch(
                "markdown_explicit_files.open_checked_file", side_effect=fail_close
            ) as opened:
                code = check_files(
                    ["first.md", "second.md"],
                    root,
                    scan=lambda stream, name: ["controlled finding"],
                    display=lambda value: value,
                    stdout=output,
                    stderr=errors,
                )
            self.assertEqual((code, events, opened.call_count), (1, ["closed"], 1))
            self.assertEqual(
                errors.getvalue(),
                "Unable to write findings: ValueError; unable to close checked input: "
                "PermissionError: controlled close failure\n",
            )
            self.assertNotIn(marker, errors.getvalue())

    def test_unavailable_diagnostic_sink_preserves_terminal_result_and_cleanup(self) -> None:
        events: list[str] = []

        @contextmanager
        def tracked_open(trusted_root: Path, checked: CheckedFile) -> Iterator[BinaryIO]:
            try:
                with open_checked_file(trusted_root, checked) as stream:
                    yield stream
            finally:
                events.append("closed")

        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            for name in ("first.md", "second.md"):
                (root / name).write_bytes(b"ordinary text")
            output, errors = io.StringIO(), io.StringIO()
            output.close()
            errors.close()
            with patch(
                "markdown_explicit_files.open_checked_file", side_effect=tracked_open
            ) as opened:
                code = check_files(
                    ["first.md", "second.md"],
                    root,
                    scan=lambda stream, name: ["controlled finding"],
                    display=lambda value: value,
                    stdout=output,
                    stderr=errors,
                )
            self.assertEqual((code, events, opened.call_count), (1, ["closed"], 1))

    def test_scanner_errors_keep_input_context_and_continue(self) -> None:
        marker = "controlled-private-marker"
        for error in (
            ValueError(marker),
            OSError(errno.EIO, "controlled input failure", marker),
        ):
            with self.subTest(error_type=type(error).__name__):
                self._exercise_input_failure(error, marker)

    def _exercise_input_failure(self, error: OSError | ValueError, marker: str) -> None:
        scanned: list[str] = []

        def scan(stream: BinaryIO, name: str) -> Iterator[str]:
            scanned.append(name)
            if name == "first.md":
                raise error
            yield "retained later finding"

        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            for name in ("first.md", "second.md"):
                (root / name).write_bytes(b"ordinary text")
            output, errors = io.StringIO(), io.StringIO()
            code = check_files(
                ["first.md", "second.md"],
                root,
                scan=scan,
                display=lambda value: value,
                stdout=output,
                stderr=errors,
            )
            self.assertEqual((code, scanned), (1, ["first.md", "second.md"]))
            self.assertEqual(output.getvalue(), "retained later finding\n")
            reason = type(error).__name__
            if isinstance(error, OSError):
                reason += ": controlled input failure"
            self.assertEqual(errors.getvalue(), f"first.md: unable to read file ({reason})\n")
            self.assertNotIn(marker, errors.getvalue())

    def test_native_cli_failure_modes_preserve_exit_one(self) -> None:
        for mode in (
            "write",
            "flush",
            "both",
            "write-only",
            "write-only-both",
            "native-pipe",
            "closed",
            "healthy",
        ):
            with self.subTest(mode=mode), TemporaryDirectory() as temporary:
                root = Path(temporary).resolve()
                target = root / ".github" / "scripts"
                target.mkdir(parents=True)
                for source in (
                    SCRIPTS / "check_invisible_characters.py",
                    SCRIPTS / "invisible_unicode_data.py",
                    *SCRIPTS.glob("markdown_*.py"),
                ):
                    shutil.copyfile(source, target / source.name)
                (root / "note.md").write_bytes("\u200b".encode("utf-8"))
                child = """import errno,io,os,runpy,sys
from pathlib import Path
mode=MODE
class FailedStream(io.StringIO):
    def write(self,value):
        if mode != "flush":
            raise BrokenPipeError(errno.EPIPE,"controlled stream failure")
        return super().write(value)
    def flush(self):
        raise BrokenPipeError(errno.EPIPE,"controlled stream failure")
class WriteOnlyFailedStream(FailedStream):
    def flush(self):
        return io.StringIO.flush(self)
class FlushOnlyFailedStream(FailedStream):
    def write(self,value):
        return io.StringIO.write(self,value)
script=Path(".github/scripts/check_invisible_characters.py").resolve()
sys.path.insert(0,str(script.parent))
sys.argv=[str(script),"note.md"]
if mode == "native-pipe":
    reader,writer=os.pipe()
    os.dup2(writer,sys.stdout.fileno())
    os.close(reader)
    os.close(writer)
elif mode == "closed":
    sys.stdout=io.StringIO()
    sys.stdout.close()
elif mode in ("write-only","write-only-both"):
    sys.stdout=WriteOnlyFailedStream()
    if mode == "write-only-both":
        sys.stderr=FlushOnlyFailedStream()
elif mode != "healthy":
    sys.stdout=FailedStream()
    if mode == "both":
        sys.stderr=FailedStream()
try:
    runpy.run_path(str(script),run_name="__main__")
except SystemExit as error:
    if error.code != 1:
        raise AssertionError("unexpected entry status")
    Path("guard-finished").write_text("1",encoding="ascii")
    if mode == "healthy":
        print("controlled healthy tail",flush=True)
    raise
""".replace("MODE", repr(mode))
                result = run_git_query(
                    Path(sys.executable),
                    root,
                    ["-S", "-c", child],
                    accepted_exits=(1,),
                )
                self.assertEqual((root / "guard-finished").read_bytes(), b"1")
                if mode == "healthy":
                    self.assertIn(b"note.md:1:1", result)
                    self.assertIn(b"controlled healthy tail", result.splitlines())
                else:
                    self.assertEqual(result, b"")


class ExplicitDispatchTests(unittest.TestCase):
    """Exercise literal argument order, native Git decisions, and archive behavior."""

    def _run(self, root: Path, arguments: list[str]) -> tuple[int, str, str]:
        policy = load_unicode_policy()
        output_stream, error_stream = io.StringIO(), io.StringIO()
        code = check_files(
            arguments,
            root,
            scan=lambda stream, path: scan_bytes(stream.read(), path, policy),
            display=lambda path: escape_filename(path, policy),
            stdout=output_stream,
            stderr=error_stream,
        )
        return code, output_stream.getvalue(), error_stream.getvalue()

    def test_input_error_presentation_preserves_safe_typed_diagnostics(self) -> None:
        marker = "controlled-private-marker"

        class UnprintableValueError(ValueError):
            def __str__(self) -> str:
                raise AssertionError("ordinary ValueError must not be stringified")

        cases: tuple[tuple[Exception, str], ...] = (
            (ValueError(marker), "unable to read file (ValueError)"),
            (UnprintableValueError(marker), "unable to read file (UnprintableValueError)"),
            (
                InputPathError("controlled domain failure", "link"),
                "controlled domain failure (component link)",
            ),
            (
                UnicodeEncodeError("utf-8", "\ud800", 0, 1, "controlled encoding failure"),
                "cannot represent this filename in the Git index at character 1",
            ),
            (
                PermissionError(errno.EACCES, "controlled permission failure", marker),
                "unable to read file (PermissionError: controlled permission failure)",
            ),
            (OSError(), "unable to read file (OSError: I/O error)"),
        )
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            for error, expected in cases:
                with (
                    self.subTest(error_type=type(error).__name__),
                    patch("markdown_explicit_files.resolve_input", side_effect=error),
                    patch("markdown_explicit_files.load_git_inventory") as inventory,
                    patch("markdown_explicit_files.open_checked_file") as opened,
                ):
                    code, standard_output, standard_error = self._run(root, ["literal.md"])
                    inventory.assert_not_called()
                    opened.assert_not_called()
                    self.assertEqual((code, standard_output), (1, ""))
                    self.assertEqual(standard_error, f"literal.md: {expected}\n")
                    self.assertNotIn(marker, standard_error)

    def test_fatal_error_presentation_preserves_safe_typed_diagnostics(self) -> None:
        marker = "controlled-private-marker"

        class UnprintableValueError(ValueError):
            def __str__(self) -> str:
                raise AssertionError("ordinary ValueError must not be stringified")

        cases: tuple[tuple[Exception, str], ...] = (
            (ValueError(marker), "ValueError"),
            (UnprintableValueError(marker), "UnprintableValueError"),
            (InputPathError("controlled domain failure"), "controlled domain failure"),
            (MarkdownGitError("controlled query failure"), "controlled query failure"),
            (
                PermissionError(errno.EACCES, "controlled permission failure", marker),
                "PermissionError: controlled permission failure",
            ),
            (OSError(), "OSError: I/O error"),
        )
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / "eligible.md").write_bytes(b"ordinary text\n")
            for error, expected in cases:
                with (
                    self.subTest(error_type=type(error).__name__),
                    patch("markdown_explicit_files.load_git_inventory", side_effect=error),
                    patch("markdown_explicit_files.open_checked_file") as opened,
                ):
                    code, standard_output, standard_error = self._run(root, ["eligible.md"])
                    opened.assert_not_called()
                    self.assertEqual((code, standard_output), (1, ""))
                    self.assertEqual(
                        standard_error, f"Unable to classify explicit Markdown files: {expected}\n"
                    )
                    self.assertNotIn(marker, standard_error)

    def test_archive_checks_later_and_repeated_literal_arguments(self) -> None:
        with TemporaryDirectory() as timebox:
            root = Path(timebox).resolve()
            (root / "-literal.md").write_bytes("\u200b\u200b".encode())
            (root / "later.md").write_bytes("\u200b".encode())
            with patch("markdown_git_worktree.find_git_program") as git:
                code, standard_output, standard_error = self._run(
                    root, ["-literal.md", "missing.md", "later.md", "-literal.md"]
                )
            git.assert_not_called()
            self.assertEqual(code, 1)
            self.assertEqual(
                [entry.split(": invisible character")[0] for entry in standard_output.splitlines()],
                [
                    "-literal.md:1:1",
                    "-literal.md:1:2",
                    "later.md:1:1",
                    "-literal.md:1:1",
                    "-literal.md:1:2",
                ],
            )
            self.assertIn("missing.md: no filesystem entry", standard_error)

    def test_native_cli_preserves_combined_output_order(self) -> None:
        with TemporaryDirectory() as timebox:
            root = Path(timebox).resolve()
            target_scripts = root / ".github" / "scripts"
            target_scripts.mkdir(parents=True)
            for source in (
                SCRIPTS / "check_invisible_characters.py",
                SCRIPTS / "invisible_unicode_data.py",
                *SCRIPTS.glob("markdown_*.py"),
            ):
                shutil.copyfile(source, target_scripts / source.name)
            for filename in ("-first.md", "last.md"):
                (root / filename).write_bytes("\u200b".encode())
            result = _run_native_command(
                [
                    sys.executable,
                    "-S",
                    str(target_scripts / "check_invisible_characters.py"),
                    "-first.md",
                    "missing.md",
                    "last.md",
                ],
                working_directory=root,
                standard_error_mode="merge",
            )
            self.assertEqual(result.returncode, 1, result.stdout)
            lines = result.stdout.decode("utf-8").splitlines()
            self.assertEqual(
                [line.split(":", 1)[0] for line in lines],
                ["-first.md", "missing.md", "last.md"],
            )

    def test_fatal_git_failure_precedes_all_content_reads(self) -> None:
        with TemporaryDirectory() as timebox:
            root = Path(timebox).resolve()
            (root / "eligible.md").write_bytes("\u200b".encode())
            with (
                patch(
                    "markdown_explicit_files.load_git_inventory",
                    side_effect=MarkdownGitError("test inventory failure"),
                ),
                patch("markdown_explicit_files.open_checked_file") as opened,
            ):
                code, standard_output, standard_error = self._run(
                    root, ["first.md", "eligible.md", "last.md"]
                )
            opened.assert_not_called()
            self.assertEqual((code, standard_output), (1, ""))
            self.assertEqual(
                [line.split(":")[0] for line in standard_error.splitlines()],
                [
                    "first.md",
                    "last.md",
                    "Unable to classify explicit Markdown files",
                ],
            )
            self.assertIn("test inventory failure", standard_error)

    def test_missing_runtime_api_and_no_eligible_paths_do_not_query_git(self) -> None:
        with TemporaryDirectory() as timebox:
            root = Path(timebox).resolve()
            with patch("markdown_explicit_files.load_git_inventory") as inventory:
                code, standard_output, standard_error = self._run(root, [])
                self.assertEqual((code, standard_output), (1, ""))
                self.assertIn("at least one filename", standard_error)
                code, standard_output, standard_error = self._run(root, [""])
                self.assertEqual((code, standard_output), (1, ""))
                self.assertIn("empty filename", standard_error)
                with (
                    patch.object(Path, "is_junction", None),
                    patch("markdown_explicit_files.resolve_input") as resolver,
                ):
                    code, standard_output, standard_error = self._run(root, ["other.md"])
                resolver.assert_not_called()
                self.assertEqual((code, standard_output), (1, ""))
                self.assertIn("Path.is_junction and ntpath.isreserved", standard_error)
            inventory.assert_not_called()

    def test_native_checked_index_placeholder_and_worktree_type_change(self) -> None:
        try:
            git_program = find_git_program()
        except MarkdownGitError:
            self.skipTest("Native Git is unavailable")
        with TemporaryDirectory() as timebox:
            root = Path(timebox).resolve()

            def git(*arguments: str, content: bytes | None = None) -> bytes:
                result = _run_native_command(
                    [str(git_program), *arguments],
                    working_directory=root,
                    environment=git_environment(),
                    input_bytes=b"" if content is None else content,
                    standard_error_mode="inherit",
                )
                self.assertEqual(result.returncode, 0, result.stdout)
                return result.stdout

            git("init", "-q")
            git("config", "core.symlinks", "false")
            fixture = "\u200b.txt".encode()
            (root / "placeholder.md").write_bytes(fixture)
            object_identifier = (
                git("hash-object", "-w", "--stdin", content=fixture).decode().strip()
            )
            git(
                "update-index", "--add", "--cacheinfo", f"120000,{object_identifier},placeholder.md"
            )
            (root / "unrelated.md").write_text("ordinary\n", encoding="utf-8")
            git("add", "unrelated.md")
            with (
                patch("markdown_explicit_files.open_checked_file") as opened,
                patch("markdown_git_worktree.run_git_query", wraps=run_git_query) as query,
            ):
                code, standard_output, standard_error = self._run(root, ["placeholder.md"])
            opened.assert_not_called()
            native = [call for call in query.call_args_list if "diff-files" in call.args[2]]
            self.assertEqual(len(native), 1)
            self.assertFalse(any("core.symlinks=" in token for token in native[0].args[2]))
            self.assertEqual(native[0].kwargs["index"].name, "index")
            self.assertEqual((code, standard_output), (0, ""))
            self.assertIn(
                "placeholder.md: skipped checkout placeholder (Git index symbolic link)",
                standard_error,
            )
            git("config", "core.symlinks", "true")
            with patch("markdown_git_worktree.run_git_query", wraps=run_git_query) as query:
                code, standard_output, standard_error = self._run(root, ["placeholder.md"])
            native = [call for call in query.call_args_list if "diff-files" in call.args[2]]
            self.assertEqual(len(native), 1)
            self.assertEqual(native[0].args[2][-2:], ["--", "placeholder.md"])
            self.assertIn("--no-renames", native[0].args[2])
            self.assertTrue(native[0].kwargs["reject_stderr"])
            self.assertEqual(native[0].kwargs["index"].name, "index")
            self.assertEqual((code, standard_error), (1, ""))
            self.assertIn("placeholder.md:1:1: invisible character U+200B", standard_output)

    def test_distinct_hardlink_has_its_own_directory_entry(self) -> None:
        with TemporaryDirectory() as timebox:
            root = Path(timebox).resolve()
            original = root / "original.md"
            alias = root / "distinct.md"
            original.write_bytes(b"fixture\n")
            try:
                os.link(original, alias)
            except NotImplementedError:
                self.skipTest("Native hardlink creation is unavailable")
            except OSError as error:
                if error.errno in {errno.ENOTSUP, getattr(errno, "EOPNOTSUPP", errno.ENOTSUP)}:
                    self.skipTest("Native filesystem does not support hardlinks")
                raise
            self.assertEqual(set(os.listdir(root)), {original.name, alias.name})
            self.assertTrue(stat.S_ISREG(original.lstat().st_mode))
            self.assertTrue(stat.S_ISREG(alias.lstat().st_mode))
            left, right = resolve_input(original.name, root), resolve_input(alias.name, root)
            self.assertTrue(os.path.samestat(left.status, right.status))
            self.assertFalse(same_checked_entry(root, left, right))

    def test_case_alias_matches_a_proved_native_entry(self) -> None:
        with TemporaryDirectory() as timebox:
            root = Path(timebox).resolve()
            (root / "Stored").mkdir()
            (root / "Stored" / "Note.md").write_bytes(b"fixture\n")
            alias = "stored/note.md"
            if not (root / alias).is_file():
                self.skipTest("Native filesystem distinguishes these case spellings")
            original = resolve_input("Stored/Note.md", root)
            self.assertTrue(same_checked_entry(root, original, resolve_input(alias, root)))

    def test_all_stage_and_repeated_status_decisions_keep_independent_outcomes(self) -> None:
        object_identifier = b"1" * 40
        cases: tuple[tuple[tuple[bytes, ...], dict[bytes, list[bytes]], bool], ...] = (
            ((b"120000", b"120000"), {}, True),
            ((b"120000", b"100644"), {}, False),
            ((b"100644", b"120000"), {}, False),
            ((b"120000", b"120000"), {b"note.md": [b"U", b"T"]}, False),
            ((b"120000", b"120000"), {b"note.md": [b"T", b"U"]}, False),
        )
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / "note.md").write_bytes("\u200b".encode())
            for modes, status, skip in cases:
                records = b"".join(
                    mode + b" " + object_identifier + f" {stage}\tnote.md\0".encode()
                    for stage, mode in enumerate(modes, 1)
                )
                inventory = SimpleNamespace(
                    entries=_parse_index_entries(records),
                    worktree_status=lambda _, result=status: result,
                )
                with (
                    self.subTest(modes=modes, status=status),
                    patch("markdown_explicit_files.load_git_inventory", return_value=inventory),
                ):
                    code, standard_output, standard_error = self._run(root, ["note.md"])
                self.assertEqual(code, 0 if skip else 1)
                self.assertEqual("Git index symbolic link" in standard_error, skip)
                self.assertEqual("invisible character U+200B" in standard_output, not skip)

    def test_both_missing_api_controls_prevent_resolution_and_reading(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / "note.md").write_bytes(b"ordinary text\n")
            self.assertEqual(self._run(root, ["note.md"]), (0, "", ""))
            for attribute in ("Path.is_junction", "ntpath.isreserved"):
                module, name = attribute.split(".")
                owner = Path if module == "Path" else ntpath
                with (
                    self.subTest(attribute=attribute),
                    patch.object(owner, name, None),
                    patch("markdown_explicit_files.resolve_input") as resolver,
                    patch("markdown_explicit_files.open_checked_file") as reader,
                ):
                    code, standard_output, standard_error = self._run(root, ["note.md"])
                resolver.assert_not_called()
                reader.assert_not_called()
                self.assertEqual((code, standard_output), (1, ""))
                self.assertIn("Path.is_junction and ntpath.isreserved", standard_error)

    def test_failed_root_queries_preserve_causes_and_prevent_content_reads(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / ".git").mkdir()
            (root / "eligible.md").write_bytes("\u200b".encode())
            for returned, fragment in (
                (b"", "empty path"),
                (b"relative\n", "relative path"),
                (b"/root\0extra\n", "NUL"),
            ):
                with (
                    self.subTest(returned=returned),
                    patch(
                        "markdown_git_worktree.find_git_program", return_value=Path(sys.executable)
                    ),
                    patch("markdown_git_worktree.run_git_query", return_value=returned),
                    patch("markdown_explicit_files.open_checked_file") as opened,
                ):
                    code, standard_output, standard_error = self._run(
                        root, ["missing.md", "eligible.md"]
                    )
                opened.assert_not_called()
                self.assertEqual((code, standard_output), (1, ""))
                self.assertTrue(standard_error.startswith("missing.md: no filesystem entry"))
                self.assertIn(fragment, standard_error)

    def _git(
        self,
        root: Path,
        *arguments: str,
        content: bytes | None = None,
        index: Path | None = None,
        maximum_output_bytes: int = 1024 * 1024,
    ) -> bytes:
        try:
            program = find_git_program()
        except MarkdownGitError:
            self.skipTest("Native Git is unavailable")
        result = _run_native_command(
            [str(program), *arguments],
            working_directory=root,
            environment=git_environment(index),
            input_bytes=content,
            maximum_output_bytes=maximum_output_bytes,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_native_explicit_tracked_untracked_ignored_and_force_added_files(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            self._git(root, "init", "-q")
            (root / ".gitignore").write_bytes(b"ignored.md\nforce.md\n")
            names = ["tracked.md", "untracked.md", "ignored.md", "force.md"]
            for name in names:
                (root / name).write_bytes("\u200b".encode())
            self._git(root, "add", "tracked.md")
            self._git(root, "add", "-f", "force.md")
            code, standard_output, standard_error = self._run(root, names)
            self.assertEqual((code, standard_error), (1, ""))
            self.assertEqual(
                [line.split(":", 1)[0] for line in standard_output.splitlines()], names
            )
            archive = root / "archive"
            archive.mkdir()
            (archive / "note.md").write_bytes("\u200b".encode())
            with patch("markdown_git_worktree.find_git_program") as query:
                code, standard_output, standard_error = self._run(archive, ["note.md"])
            query.assert_not_called()
            self.assertEqual((code, standard_error), (1, ""))
            self.assertIn("invisible character U+200B", standard_output)

    def test_native_large_index_checks_selected_content_and_skips_placeholder(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            self._git(root, "init", "-q")
            self._git(root, "config", "core.symlinks", "false")
            content = "\u200b".encode()
            (root / "ordinary.md").write_bytes(content)
            (root / "placeholder.md").write_bytes(content)
            self._git(root, "add", "ordinary.md")
            object_identifier = self._git(
                root, "hash-object", "-w", "--stdin", content=content
            ).strip()
            records = [b"120000 " + object_identifier + b"\tplaceholder.md\n"]
            for number in range(8_000):
                name = f"unrelated-{number:05d}-{'x' * 100}.md".encode("ascii")
                records.append(b"100644 " + object_identifier + b"\t" + name + b"\n")
            index_input = b"".join(records)
            self.assertGreater(len(index_input), 1024 * 1024)
            self._git(root, "update-index", "--index-info", content=index_input)
            listing = self._git(
                root, "ls-files", "--stage", "-z", maximum_output_bytes=4 * 1024 * 1024
            )
            self.assertGreater(len(listing), 1024 * 1024)
            self.assertEqual(len(listing.split(b"\0")) - 1, 8_002)

            code, standard_output, standard_error = self._run(
                root, ["ordinary.md", "placeholder.md"]
            )
            self.assertEqual(code, 1)
            self.assertTrue(
                standard_output.startswith("ordinary.md:1:1: invisible character U+200B")
            )
            self.assertEqual(len(standard_output.splitlines()), 1)
            self.assertIn("placeholder.md: skipped checkout placeholder", standard_error)

    def test_native_relative_checked_index_and_ineligible_default_fallback(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            self._git(root, "init", "-q")
            self._git(root, "config", "core.symlinks", "false")
            content = "\u200b".encode()
            (root / "note.md").write_bytes(content)
            self._git(root, "add", "note.md")
            alternate = root / ".git" / "next-index-123.lock"
            self._git(root, "read-tree", "--empty", index=alternate)
            object_identifier = (
                self._git(root, "hash-object", "-w", "--stdin", content=content).decode().strip()
            )
            self._git(
                root,
                "update-index",
                "--add",
                "--cacheinfo",
                f"120000,{object_identifier},note.md",
                index=alternate,
            )
            entry_base = root / "caller"
            entry_base.mkdir()
            for inherited, skip in (
                (os.path.relpath(alternate, entry_base), True),
                (str(root / ".git" / "arbitrary-index"), False),
            ):
                with (
                    self.subTest(inherited=inherited),
                    chdir(entry_base),
                    patch.dict(os.environ, {"GIT_INDEX_FILE": inherited}),
                    patch("markdown_git_worktree.run_git_query", wraps=run_git_query) as query,
                ):
                    code, standard_output, standard_error = self._run(root, ["note.md"])
                self.assertEqual(code, 0 if skip else 1)
                self.assertEqual("Git index symbolic link" in standard_error, skip)
                self.assertEqual("invisible character U+200B" in standard_output, not skip)
                associated = [
                    call
                    for call in query.call_args_list
                    if {"ls-files", "diff-files"}.intersection(call.args[2])
                ]
                self.assertEqual(len(associated), 2 if skip else 1)
                self.assertTrue(
                    all(
                        call.kwargs["index"] == (alternate if skip else root / ".git" / "index")
                        for call in associated
                    )
                )

    def _native_coexisting_alias_pair(self, root: Path) -> tuple[str, str]:
        """Choose only a proved pair in this fixture directory, leaving it unchanged."""
        pairs = (
            ("stra\u00dfe.md", "strasse.md", "strasse.md"),
            ("office-\ufb03.md", "office-ffi.md", "office-ffi.md"),
            ("latin-\u017f.md", "latin-s.md", "latin-s.md"),
            ("sign-\u212a.md", "sign-k.md", "sign-k.md"),
        )
        for stored, addressed, expected in pairs:
            self.assertEqual(alias_key((stored,)), (expected,))
            self.assertEqual(alias_key((addressed,)), (expected,))
            before = set(os.listdir(root))
            left_created = False
            right_created = False
            try:
                with (root / stored).open("xb") as writer:
                    left_created = True
                    writer.write(b"left probe\n")
                try:
                    with (root / addressed).open("xb") as writer:
                        right_created = True
                        writer.write(b"right probe\n")
                except FileExistsError:
                    self.assertEqual(len(set(os.listdir(root)) - before), 1)
                    self.assertEqual((root / addressed).read_bytes(), b"left probe\n")
                    self.assertTrue(
                        same_checked_entry(
                            root, resolve_input(stored, root), resolve_input(addressed, root)
                        )
                    )
                    continue
                self.assertEqual(len(set(os.listdir(root)) - before), 2)
                left_status = (root / stored).lstat()
                right_status = (root / addressed).lstat()
                self.assertTrue(stat.S_ISREG(left_status.st_mode))
                self.assertTrue(stat.S_ISREG(right_status.st_mode))
                self.assertFalse(os.path.samestat(left_status, right_status))
                self.assertEqual((root / stored).read_bytes(), b"left probe\n")
                self.assertEqual((root / addressed).read_bytes(), b"right probe\n")
                return stored, addressed
            finally:
                if right_created:
                    (root / addressed).unlink()
                if left_created:
                    (root / stored).unlink()
        self.skipTest("None of the four tested natural shortlist pairs coexists here")

    def _assert_rejected_alias_candidate(
        self, candidate_kind: Literal["hardlink", "symlink"], *, natural_pair: bool
    ) -> None:
        policy = load_unicode_policy()
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            self._git(root, "init", "-q")
            self._git(root, "config", "core.symlinks", "false")
            if natural_pair:
                stored, addressed = self._native_coexisting_alias_pair(root)
                self.assertEqual(alias_key((stored,)), alias_key((addressed,)))
            else:
                stored, addressed = "candidate.md", "requested.md"
                self.assertNotEqual(alias_key((stored,)), alias_key((addressed,)))
            candidate = root / stored
            requested = root / addressed
            target = root / "target.md"
            content = "\u200b".encode()
            requested.write_bytes(content)
            target.write_bytes(b"unchanged target\n")
            if candidate_kind == "hardlink":
                try:
                    os.link(requested, candidate)
                except NotImplementedError:
                    self.skipTest("Native hardlink creation is unavailable")
                except OSError as error:
                    if error.errno in {errno.ENOTSUP, getattr(errno, "EOPNOTSUPP", errno.ENOTSUP)}:
                        self.skipTest("Native filesystem does not support hardlinks")
                    raise
                self.assertTrue(stat.S_ISREG(candidate.lstat().st_mode))
                left = resolve_input(stored, root)
                right = resolve_input(addressed, root)
                self.assertTrue(os.path.samestat(left.status, right.status))
                self.assertFalse(same_checked_entry(root, left, right))
                staged_content = content
            else:
                try:
                    candidate.symlink_to(target)
                except OSError as error:
                    if getattr(error, "winerror", None) == 1314 or error.errno in {
                        errno.EPERM,
                        errno.EACCES,
                        errno.ENOTSUP,
                    }:
                        self.skipTest("Native symlink creation is unavailable")
                    raise
                self.assertTrue(stat.S_ISLNK(candidate.lstat().st_mode))
                staged_content = b"target.md"
            self.assertTrue(stat.S_ISREG(requested.lstat().st_mode))
            self.assertEqual(len(set(os.listdir(root)) - {".git", "target.md"}), 2)
            object_identifier = (
                self._git(root, "hash-object", "-w", "--stdin", content=staged_content)
                .decode("ascii")
                .strip()
            )
            self._git(
                root,
                "update-index",
                "--add",
                "--cacheinfo",
                f"120000,{object_identifier},{stored}",
            )

            def controlled_shortlist(parts: tuple[str, ...]) -> tuple[str, ...]:
                if parts in {(stored,), (addressed,)}:
                    return ("controlled-shortlist.md",)
                return alias_key(parts)

            resolved_paths: list[Path] = []
            native_resolve = Path.resolve

            def observed_resolution(path: Path, strict: bool = False) -> Path:
                resolved_paths.append(path)
                return native_resolve(path, strict=strict)

            with (
                patch.object(Path, "resolve", new=observed_resolution),
                (
                    nullcontext()
                    if natural_pair
                    else patch(
                        "markdown_explicit_files.alias_key", side_effect=controlled_shortlist
                    )
                ),
                patch("markdown_explicit_files.resolve_input", wraps=resolve_input) as resolver,
                patch(
                    "markdown_explicit_files.open_checked_file", wraps=open_checked_file
                ) as reader,
            ):
                code, standard_output, standard_error = self._run(root, [addressed])
            self.assertTrue(any(call.args[0] == stored for call in resolver.call_args_list))
            if candidate_kind == "symlink":
                self.assertNotIn(candidate, resolved_paths)
            reader.assert_called_once()
            self.assertEqual(reader.call_args.args[0], root)
            self.assertEqual(reader.call_args.args[1].parts, (addressed,))
            self.assertEqual((code, standard_error), (1, ""))
            self.assertEqual(len(standard_output.splitlines()), 1)
            self.assertTrue(
                standard_output.startswith(
                    escape_filename(addressed, policy) + ":1:1: invisible character U+200B "
                )
            )
            self.assertEqual(requested.read_bytes(), content)
            candidate.unlink()
            self.assertEqual(requested.read_bytes(), content)
            self.assertEqual(target.read_bytes(), b"unchanged target\n")

    def test_native_hardlink_shortlist_candidate_does_not_exempt_requested_file(self) -> None:
        self._assert_rejected_alias_candidate("hardlink", natural_pair=True)

    def test_controlled_shortlist_hardlink_does_not_exempt_requested_file(self) -> None:
        self._assert_rejected_alias_candidate("hardlink", natural_pair=False)

    def test_native_unsafe_alias_candidate_does_not_exempt_requested_file(self) -> None:
        self._assert_rejected_alias_candidate("symlink", natural_pair=True)

    def test_controlled_shortlist_symlink_does_not_exempt_requested_file(self) -> None:
        self._assert_rejected_alias_candidate("symlink", natural_pair=False)

    def _assert_alias_placeholder_yields_to_exact_stage(
        self, stored: str, addressed: str, *, controlled_identity: bool = False
    ) -> None:
        policy = load_unicode_policy()
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            self._git(root, "init", "-q")
            self._git(root, "config", "core.symlinks", "false")
            self._git(root, "config", "core.ignorecase", "false")
            content = "\u200b".encode()
            (root / stored).write_bytes(content)
            if not (root / addressed).is_file():
                if controlled_identity:
                    (root / addressed).write_bytes(content)
                else:
                    self.skipTest("Native filesystem distinguishes these alias spellings")
            self.assertEqual(alias_key((stored,)), alias_key((addressed,)))
            if not controlled_identity:
                self.assertTrue(
                    same_checked_entry(
                        root, resolve_input(stored, root), resolve_input(addressed, root)
                    )
                )
            object_identifier = self._git(
                root, "hash-object", "-w", "--stdin", content=content
            ).strip()
            self._git(
                root,
                "update-index",
                "--add",
                "-z",
                "--index-info",
                content=b"120000 " + object_identifier + b"\t" + stored.encode("utf-8") + b"\0",
            )
            with (
                patch("markdown_explicit_files.same_checked_entry", return_value=True)
                if controlled_identity
                else nullcontext()
            ):
                with patch(
                    "markdown_explicit_files.open_checked_file", wraps=open_checked_file
                ) as reader:
                    code, standard_output, standard_error = self._run(root, [addressed])
                reader.assert_not_called()
                self.assertEqual((code, standard_output), (0, ""))
                self.assertEqual(
                    standard_error,
                    escape_filename(addressed, policy)
                    + ": skipped checkout placeholder (Git index symbolic link)\n",
                )
                self._git(
                    root,
                    "update-index",
                    "--add",
                    "-z",
                    "--index-info",
                    content=b"100644 "
                    + object_identifier
                    + b"\t"
                    + addressed.encode("utf-8")
                    + b"\0",
                )
                listing = self._git(root, "ls-files", "--stage", "-z")
                self.assertTrue(listing.endswith(b"\0"))
                self.assertEqual(
                    set(listing.split(b"\0")[:-1]),
                    {
                        b"120000 " + object_identifier + b" 0\t" + stored.encode("utf-8"),
                        b"100644 " + object_identifier + b" 0\t" + addressed.encode("utf-8"),
                    },
                )
                additional = root / "additional.md"
                additional_content = b"later ordinary file\n"
                additional.write_bytes(additional_content)
                with patch(
                    "markdown_explicit_files.open_checked_file", wraps=open_checked_file
                ) as reader:
                    code, standard_output, standard_error = self._run(
                        root, [addressed, additional.name]
                    )
                self.assertEqual(
                    [call.args[1].parts for call in reader.call_args_list],
                    [(addressed,), (additional.name,)],
                )
                self.assertTrue(all(call.args[0] == root for call in reader.call_args_list))
                self.assertEqual(additional.read_bytes(), additional_content)
                self.assertEqual((code, standard_error), (1, ""))
                self.assertEqual(len(standard_output.splitlines()), 1)
                self.assertTrue(
                    standard_output.startswith(
                        escape_filename(addressed, policy) + ":1:1: invisible character U+200B "
                    )
                )
            self.assertEqual((root / stored).read_bytes(), content)
            self.assertEqual((root / addressed).read_bytes(), content)

    def test_native_case_alias_selects_only_its_proved_index_entry(self) -> None:
        self._assert_alias_placeholder_yields_to_exact_stage("Stored.md", "stored.md")

    def test_native_normalization_alias_selects_only_its_proved_index_entry(self) -> None:
        self._assert_alias_placeholder_yields_to_exact_stage("caf\u00e9.md", "cafe\u0301.md")

    def test_controlled_same_entry_alias_yields_to_exact_regular_stage(self) -> None:
        self._assert_alias_placeholder_yields_to_exact_stage(
            "Stored.md", "stored.md", controlled_identity=True
        )

    @unittest.skipIf(os.name == "nt", "native POSIX byte filenames are not Windows UTF-8 paths")
    def test_native_selected_posix_byte_name_reads_or_reports_actual_refusal(self) -> None:
        policy = load_unicode_policy()
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            self._git(root, "init", "-q")
            raw_name = b"selected-\xff.md"
            raw = os.fsencode(root) + b"/" + raw_name
            selected = os.fsdecode(raw_name)
            self.assertEqual(os.fsencode(root / selected), raw)
            content = "\u200b".encode()
            creation_error: OSError | None = None
            try:
                with open(raw, "xb") as writer:
                    writer.write(content)
            except OSError as error:
                if error.errno != errno.EILSEQ:
                    raise
                creation_error = error
            expected_error = ""
            if creation_error is None:
                self._git(root, "add", selected)
            else:
                try:
                    os.lstat(root / selected)
                except OSError as lookup_error:
                    displayed = escape_filename(selected, policy)
                    if isinstance(lookup_error, (FileNotFoundError, NotADirectoryError)) or (
                        lookup_error.errno in {errno.ELOOP, errno.ENAMETOOLONG}
                    ):
                        expected_error = (
                            displayed + ": no filesystem entry (component " + displayed + ")\n"
                        )
                    else:
                        expected_error = (
                            displayed
                            + ": unable to read file ("
                            + type(lookup_error).__name__
                            + ": "
                            + escape_filename(lookup_error.strerror or "I/O error", policy)
                            + ")\n"
                        )
                else:
                    self.fail("Raw creation was refused but its lookup unexpectedly succeeded")
            (root / "ordinary.md").write_bytes(content)
            with patch(
                "markdown_explicit_files.open_checked_file", wraps=open_checked_file
            ) as reader:
                code, standard_output, standard_error = self._run(root, [selected, "ordinary.md"])
            expected_reads = (
                [selected, "ordinary.md"] if creation_error is None else ["ordinary.md"]
            )
            self.assertEqual(
                [call.args[1].parts for call in reader.call_args_list],
                [(name,) for name in expected_reads],
            )
            self.assertEqual((code, standard_error), (1, expected_error))
            lines = standard_output.splitlines()
            self.assertEqual(len(lines), len(expected_reads))
            for name, line in zip(expected_reads, lines, strict=True):
                self.assertTrue(
                    line.startswith(
                        escape_filename(name, policy) + ":1:1: invisible character U+200B "
                    )
                )
            if creation_error is None:
                with open(raw, "rb") as source:
                    self.assertEqual(source.read(), content)
            self.assertEqual((root / "ordinary.md").read_bytes(), content)

    def test_native_unrelated_raw_index_name_preserves_positive_selected_read(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            self._git(root, "init", "-q")
            content = "\u200b".encode()
            (root / "ordinary.md").write_bytes(content)
            object_identifier = self._git(
                root, "hash-object", "-w", "--stdin", content=content
            ).strip()
            raw_name = b"unrelated-\xff.md"
            self._git(
                root,
                "update-index",
                "--add",
                "-z",
                "--index-info",
                content=b"100644 " + object_identifier + b"\t" + raw_name + b"\0",
            )
            listing = self._git(root, "ls-files", "--stage", "-z")
            self.assertEqual(listing, b"100644 " + object_identifier + b" 0\t" + raw_name + b"\0")
            with (
                patch(
                    "markdown_explicit_files.open_checked_file", wraps=open_checked_file
                ) as reader,
                patch("markdown_git_worktree.run_git_query", wraps=run_git_query) as query,
            ):
                code, standard_output, standard_error = self._run(root, ["ordinary.md"])
            reader.assert_called_once()
            self.assertEqual(reader.call_args.args[1].parts, ("ordinary.md",))
            self.assertFalse(any("diff-files" in call.args[2] for call in query.call_args_list))
            self.assertEqual((code, standard_error), (1, ""))
            self.assertEqual(len(standard_output.splitlines()), 1)
            self.assertTrue(
                standard_output.startswith("ordinary.md:1:1: invisible character U+200B ")
            )
            self.assertEqual((root / "ordinary.md").read_bytes(), content)

    def _assert_controlled_raw_refusal(self, error_number: int) -> None:
        policy = load_unicode_policy()
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            self._git(root, "init", "-q")
            selected = "selected-\udcff.md"
            content = "\u200b".encode()
            (root / "ordinary.md").write_bytes(content)
            native_status = os.lstat
            refused: list[str] = []

            def controlled_status(
                path: str | bytes | os.PathLike[str] | os.PathLike[bytes],
                **_status_options: object,
            ) -> object:
                if os.fsdecode(path) == str(root / selected):
                    refused.append(selected)
                    raise OSError(error_number, "controlled raw spelling refusal")
                return DEFAULT

            with (
                patch(
                    "markdown_checked_files.os.lstat",
                    wraps=native_status,
                    side_effect=controlled_status,
                ),
                patch(
                    "markdown_explicit_files.open_checked_file", wraps=open_checked_file
                ) as reader,
            ):
                code, standard_output, standard_error = self._run(root, [selected, "ordinary.md"])
            self.assertEqual(refused, [selected])
            reader.assert_called_once()
            self.assertEqual(reader.call_args.args[1].parts, ("ordinary.md",))
            displayed = escape_filename(selected, policy)
            expected_error = (
                displayed + ": no filesystem entry (component " + displayed + ")\n"
                if error_number == errno.ENOENT
                else displayed
                + ": unable to read file (OSError: controlled raw spelling refusal)\n"
            )
            self.assertEqual((code, standard_error), (1, expected_error))
            self.assertEqual(len(standard_output.splitlines()), 1)
            self.assertTrue(
                standard_output.startswith("ordinary.md:1:1: invisible character U+200B ")
            )
            self.assertEqual((root / "ordinary.md").read_bytes(), content)

    def test_controlled_raw_refusals_preserve_cause_and_later_selected_read(self) -> None:
        for error_number in (errno.EILSEQ, errno.ENOENT):
            with self.subTest(error_number=error_number):
                self._assert_controlled_raw_refusal(error_number)

    def test_controlled_raw_staged_stream_preserves_positive_selected_read(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            self._git(root, "init", "-q")
            content = "\u200b".encode()
            (root / "ordinary.md").write_bytes(content)
            self._git(root, "add", "ordinary.md")
            original_index = self._git(root, "ls-files", "--stage", "-z")
            object_identifier = self._git(
                root, "hash-object", "-w", "--stdin", content=content
            ).strip()
            records = (
                b"100644 "
                + object_identifier
                + b" 0\tunrelated-\xff.md\0"
                + b"100644 "
                + object_identifier
                + b" 0\tordinary.md\0"
            )
            received: list[bytes] = []

            def controlled_query(
                _program: Path,
                _query_root: Path,
                query_arguments: list[str],
                **query_options: object,
            ) -> object:
                if "ls-files" in query_arguments:
                    receiver = query_options.get("receive_stdout")
                    self.assertTrue(callable(receiver))
                    assert callable(receiver)
                    receiver(records)
                    received.append(records)
                    return b""
                return DEFAULT

            with (
                patch(
                    "markdown_git_worktree.run_git_query",
                    wraps=run_git_query,
                    side_effect=controlled_query,
                ),
                patch(
                    "markdown_explicit_files.open_checked_file", wraps=open_checked_file
                ) as reader,
            ):
                code, standard_output, standard_error = self._run(root, ["ordinary.md"])
            self.assertEqual(received, [records])
            reader.assert_called_once()
            self.assertEqual(reader.call_args.args[1].parts, ("ordinary.md",))
            self.assertEqual((code, standard_error), (1, ""))
            self.assertEqual(len(standard_output.splitlines()), 1)
            self.assertTrue(
                standard_output.startswith("ordinary.md:1:1: invisible character U+200B ")
            )
            self.assertEqual((root / "ordinary.md").read_bytes(), content)
            self.assertEqual(self._git(root, "ls-files", "--stage", "-z"), original_index)

    @unittest.skipUnless(os.name == "nt", "native alternate data streams require Windows")
    def test_native_alternate_stream_is_addressable_but_refused_before_status(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            ordinary = root / "ordinary.md"
            ordinary.write_bytes(b"ordinary file bytes\n")
            stream = root / "ordinary.md:alternate"
            stream.write_bytes("\u200b".encode())
            self.assertEqual(stream.read_bytes(), "\u200b".encode())
            with patch("markdown_checked_files.os.lstat") as status:
                code, standard_output, standard_error = self._run(root, [stream.name])
            status.assert_not_called()
            self.assertEqual((code, standard_output), (1, ""))
            self.assertIn("Windows-reserved name", standard_error)
            self.assertIn("Windows-safe Git name or a POSIX host", standard_error)
            self.assertEqual(ordinary.read_bytes(), b"ordinary file bytes\n")
            self.assertEqual(stream.read_bytes(), "\u200b".encode())

    def test_native_unmerged_stages_preserve_regular_precedence_and_later_type_change(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            self._git(root, "init", "-q")
            content = "\u200b".encode()
            (root / "note.md").write_bytes(content)
            object_identifier = self._git(
                root, "hash-object", "-w", "--stdin", content=content
            ).strip()
            for modes, links_enabled, skip in (
                ((b"120000",) * 3, "false", True),
                ((b"120000",) * 3, "true", False),
                ((b"120000", b"100644", b"120000"), "false", False),
            ):
                self._git(root, "update-index", "--force-remove", "--", "note.md")
                self._git(root, "config", "core.symlinks", links_enabled)
                records = b"".join(
                    modes[stage - 1] + b" " + object_identifier + f" {stage}\tnote.md\0".encode()
                    for stage in (3, 1, 2)
                )
                self._git(root, "update-index", "-z", "--index-info", content=records)
                with self.subTest(modes=modes, links_enabled=links_enabled):
                    code, standard_output, standard_error = self._run(root, ["note.md"])
                self.assertEqual(code, 0 if skip else 1)
                self.assertEqual("Git index symbolic link" in standard_error, skip)
                self.assertEqual("invisible character U+200B" in standard_output, not skip)

    def test_native_ambiguous_case_index_names_fail_without_content_reads(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            self._git(root, "init", "-q")
            self._git(root, "config", "core.symlinks", "false")
            self._git(root, "config", "core.ignorecase", "false")
            content = "\u200b".encode()
            (root / "Note.md").write_bytes(content)
            if not (root / "NOTE.md").is_file():
                self.skipTest("Native filesystem distinguishes these case spellings")
            object_identifier = (
                self._git(root, "hash-object", "-w", "--stdin", content=content).decode().strip()
            )
            for name in ("Note.md", "note.md"):
                self._git(
                    root,
                    "update-index",
                    "--add",
                    "--cacheinfo",
                    f"120000,{object_identifier},{name}",
                )
            with patch("markdown_explicit_files.open_checked_file") as opened:
                code, standard_output, standard_error = self._run(root, ["NOTE.md"])
            opened.assert_not_called()
            self.assertEqual((code, standard_output), (1, ""))
            self.assertIn("more than one index spelling", standard_error)

    def test_malformed_metadata_is_fatal_after_a_successful_same_fixture_control(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            git_directory = root / ".git"
            git_directory.mkdir()
            (git_directory / "index").write_bytes(b"controlled index metadata fixture")
            (root / "note.md").write_bytes(b"ordinary\n")
            for kind in ("stages", "worktree"):
                mode = b"100644" if kind == "stages" else b"120000"
                valid = mode + b" " + b"1" * 40 + b" 0\tnote.md\0"
                for malformed in (False, True):
                    replies = [os.fsencode(root) + b"\n", os.fsencode(git_directory) + b"\n", valid]
                    if kind == "worktree":
                        replies.append(b"T\0" if malformed else b"")
                    elif malformed:
                        replies[-1] += b"invalid staged record\0"
                    pending = iter(replies)

                    def respond(
                        *_arguments: object,
                        receive_stdout: Callable[[bytes], None] | None = None,
                        remaining: Iterator[bytes] = pending,
                        **_options: object,
                    ) -> bytes:
                        reply = next(remaining)
                        if receive_stdout is not None:
                            receive_stdout(reply)
                            return b""
                        return reply

                    with (
                        self.subTest(kind=kind, malformed=malformed),
                        patch(
                            "markdown_git_worktree.find_git_program",
                            return_value=Path(sys.executable),
                        ),
                        patch(
                            "markdown_git_worktree.safe_index_prefix",
                            return_value=["-c", "core.fsmonitor=false"],
                        ),
                        patch("markdown_git_worktree.run_git_query", side_effect=respond),
                        patch.dict(os.environ, {"GIT_INDEX_FILE": ""}),
                    ):
                        if malformed:
                            with patch("markdown_explicit_files.open_checked_file") as opened:
                                code, standard_output, standard_error = self._run(
                                    root, ["missing.md", "note.md"]
                                )
                            opened.assert_not_called()
                        else:
                            code, standard_output, standard_error = self._run(root, ["note.md"])
                    self.assertEqual(code, 1 if malformed else 0)
                    self.assertEqual(standard_output, "")
                    if malformed:
                        self.assertTrue(
                            standard_error.startswith("missing.md: no filesystem entry")
                        )
                        self.assertIn("Unable to classify explicit Markdown files", standard_error)
                    elif kind == "worktree":
                        self.assertIn("Git index symbolic link", standard_error)
                    else:
                        self.assertEqual(standard_error, "")


if __name__ == "__main__":
    print(f"Runtime Python: {sys.version.split()[0]}")
    print(f"Runtime Unicode database: {unicodedata.unidata_version}")
    unittest.main()
