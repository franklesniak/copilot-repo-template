"""Capture owned test commands with bounded output and cleanup waits."""

from __future__ import annotations

import locale
import subprocess
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from typing import IO


def run_test_command(
    command: Sequence[str],
    *,
    cwd: Path | None = None,
    encoding: str | None = None,
    timeout: float = 15,
    limit: int = 64 * 1024,
) -> subprocess.CompletedProcess[str]:
    """Keep both streams within per-stream caps and use finite post-launch waits.

    The default encoding preserves existing callers. UTF-8 producers can request
    that encoding explicitly. Descendant teardown belongs to the test creating
    those descendants; an inherited pipe cannot extend collection indefinitely.
    Operating-system process creation itself is not interruptible here.
    """
    if not 0 < timeout <= 60 or not 0 < limit <= 1024 * 1024:
        raise ValueError("Test capture requires finite positive execution/output limits.")
    process = subprocess.Popen(
        command,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
    )
    assert process.stdout is not None and process.stderr is not None
    buffers = (bytearray(), bytearray())
    exceeded = threading.Event()
    stop_reading = threading.Event()
    lock = threading.Lock()
    errors: list[Exception] = []

    def drain(stream: IO[bytes], destination: bytearray) -> None:
        try:
            while not stop_reading.is_set():
                chunk = stream.read(8192)
                if not chunk:
                    break
                with lock:
                    remaining = limit - len(destination)
                    destination.extend(chunk[:remaining])
                if len(chunk) > remaining:
                    exceeded.set()
        except Exception as error:  # noqa: BLE001 - Propagate after bounded cleanup.
            with lock:
                errors.append(error)
            exceeded.set()
        finally:
            try:
                stream.close()
            except OSError as error:
                with lock:
                    errors.append(error)

    started: list[threading.Thread] = []
    reader_streams: list[IO[bytes]] = []
    timed_out = False
    failure: BaseException | None = None
    cleanup_errors: list[Exception] = []
    returncode: int | None = None
    try:
        for stream, buffer in zip((process.stdout, process.stderr), buffers, strict=True):
            reader = threading.Thread(target=drain, args=(stream, buffer), daemon=True)
            try:
                reader.start()
            except BaseException:
                if reader.ident is not None:
                    started.append(reader)
                    reader_streams.append(stream)
                raise
            started.append(reader)
            reader_streams.append(stream)
        deadline = time.monotonic() + timeout
        while process.poll() is None and not exceeded.is_set():
            remaining_time = deadline - time.monotonic()
            if remaining_time <= 0:
                timed_out = True
                break
            exceeded.wait(min(0.05, remaining_time))
    except BaseException as error:  # noqa: BLE001 - Preserve the fault after bounded cleanup.
        failure = error
    finally:
        try:
            if process.poll() is None:
                process.kill()
        except Exception as error:  # noqa: BLE001 - Still reap and join readers.
            cleanup_errors.append(error)
        try:
            returncode = process.wait(timeout=5)
        except Exception as error:  # noqa: BLE001 - Still perform bounded collection.
            cleanup_errors.append(error)
        for stream in (process.stdout, process.stderr):
            if stream not in reader_streams:
                try:
                    stream.close()
                except Exception as error:  # noqa: BLE001 - Still join owned readers.
                    cleanup_errors.append(error)
        collection_deadline = time.monotonic() + 2
        for reader in started:
            try:
                reader.join(timeout=max(0, collection_deadline - time.monotonic()))
            except Exception as error:  # noqa: BLE001 - Attempt every bounded join.
                cleanup_errors.append(error)
        incomplete = any(reader.is_alive() for reader in started)
        stop_reading.set()
    with lock:
        output, diagnostic = (bytes(buffer) for buffer in buffers)
    if failure is not None:
        if cleanup_errors:
            failure.add_note(
                "Test child cleanup failures: "
                + ", ".join(type(error).__name__ for error in cleanup_errors)
            )
        if incomplete:
            failure.add_note("Captured-output collection is incomplete.")
        raise failure
    if cleanup_errors:
        cleanup_failure = RuntimeError(
            "Test child cleanup failed; capture cannot establish completion."
        )
        cleanup_failure.add_note(
            "Cleanup failures: " + ", ".join(type(item).__name__ for item in cleanup_errors)
        )
        if incomplete:
            cleanup_failure.add_note("Captured-output collection is also incomplete.")
        raise cleanup_failure from cleanup_errors[0]
    if incomplete:
        collection_failure = subprocess.TimeoutExpired(command, 2, output=output, stderr=diagnostic)
        collection_failure.add_note(
            "The child stopped; bounded captured-output collection is incomplete."
        )
        raise collection_failure
    if errors:
        raise RuntimeError("The test child output reader failed.") from errors[0]
    if exceeded.is_set():
        raise OverflowError(f"Test capture exceeded its {limit}-byte per-stream limit.")
    if timed_out:
        raise subprocess.TimeoutExpired(command, timeout, output=output, stderr=diagnostic)
    if returncode is None:
        raise RuntimeError("The test child has no observed exit status.")
    selected_encoding = encoding or locale.getpreferredencoding(False)

    def text(data: bytes) -> str:
        return data.decode(selected_encoding).replace("\r\n", "\n").replace("\r", "\n")

    return subprocess.CompletedProcess(command, returncode, text(output), text(diagnostic))
