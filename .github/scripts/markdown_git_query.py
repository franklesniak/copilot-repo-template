"""Run bounded, shell-free Git reads for explicit Markdown classification."""

from __future__ import annotations

import inspect
import os
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO, NotRequired, TypedDict, Unpack, overload

from markdown_git_records import MarkdownGitError

GIT_TIMEOUT_SECONDS = 30
GIT_OUTPUT_LIMIT = 1024 * 1024
GIT_INDEX_OUTPUT_LIMIT = 64 * 1024 * 1024
_READ_CHUNK_SIZE = 64 * 1024


def find_git_program() -> Path:
    """Find the native executable on absolute PATH entries."""
    program_name = "git.exe" if os.name == "nt" else "git"
    for location in os.get_exec_path():
        if not os.path.isabs(location):
            continue
        candidate = Path(location) / program_name
        if shutil.which(str(candidate)) == str(candidate):
            return candidate
    raise MarkdownGitError("Git is required to classify explicit files in this checkout")


def git_environment(index: Path | None = None) -> dict[str, str]:
    """Set only the repository-independent Git environment and a checked index."""
    environment = {
        key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")
    }
    environment.update(
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_SYSTEM=os.devnull,
        GIT_LITERAL_PATHSPECS="1",
        GIT_NO_LAZY_FETCH="1",
        GIT_NO_REPLACE_OBJECTS="1",
        GIT_OPTIONAL_LOCKS="0",
        GIT_TERMINAL_PROMPT="0",
    )
    if index is not None:
        if not index.is_absolute():
            raise MarkdownGitError("checked Git index path must be absolute")
        environment["GIT_INDEX_FILE"] = str(index)
    return environment


def _cause(error: OSError) -> str:
    return f"{type(error).__name__}: {error.strerror or 'I/O error'}"


def _run_git_query(
    program: Path,
    trusted_root: Path,
    command_arguments: list[str],
    *,
    index: Path | None = None,
    accepted_exits: tuple[int, ...] = (0,),
    reject_stderr: bool = False,
    receive_stdout: Callable[[bytes], None] | None = None,
) -> bytes:
    """Run Git with null stdin, a 30-second deadline, and bounded streams.

    Captured streams are limited to 1 MiB each. A staged-index receiver
    consumes up to 64 MiB of stdout and leaves the returned bytes empty.
    A receiver failure aborts the query and reaches the caller.
    """
    try:
        process = subprocess.Popen(
            [str(program), *command_arguments],
            cwd=trusted_root,
            env=git_environment(index),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except OSError as error:
        raise MarkdownGitError(f"Git could not start ({_cause(error)})") from error

    assert process.stdout is not None and process.stderr is not None
    output = bytearray()
    diagnostics = bytearray()
    failures: list[OSError | MarkdownGitError] = []
    failures_lock = threading.Lock()

    def stop() -> None:
        try:
            process.kill()
        except OSError:
            pass

    def collect(
        stream: BinaryIO,
        saved: bytearray,
        receive: Callable[[bytes], None] | None = None,
    ) -> None:
        remaining = GIT_OUTPUT_LIMIT if receive is None else GIT_INDEX_OUTPUT_LIMIT
        try:
            with stream:
                while chunk := stream.read(_READ_CHUNK_SIZE):
                    if len(chunk) > remaining:
                        if receive is not None:
                            raise MarkdownGitError("Git ls-files exceeded the 64-MiB output limit")
                        raise MarkdownGitError("Git query exceeded the one-MiB per-stream limit")
                    remaining -= len(chunk)
                    if receive is None:
                        saved.extend(chunk)
                    else:
                        try:
                            receive(chunk)
                        except MarkdownGitError:
                            raise
                        except Exception as error:
                            raise MarkdownGitError("Git query output receiver failed") from error
        except (OSError, MarkdownGitError) as error:
            with failures_lock:
                failures.append(error)
            stop()

    readers = [
        threading.Thread(
            target=collect, args=(process.stdout, output, receive_stdout), daemon=True
        ),
        threading.Thread(target=collect, args=(process.stderr, diagnostics), daemon=True),
    ]
    deadline = time.monotonic() + GIT_TIMEOUT_SECONDS
    for reader in readers:
        reader.start()
    try:
        process.wait(timeout=max(0.0, deadline - time.monotonic()))
    except subprocess.TimeoutExpired as error:
        stop()
        try:
            process.wait(timeout=0.2)
        except subprocess.TimeoutExpired:
            pass
        raise MarkdownGitError(
            f"Git query timed out after {GIT_TIMEOUT_SECONDS} seconds"
        ) from error
    for reader in readers:
        reader.join(timeout=max(0.0, deadline - time.monotonic()))
    if any(reader.is_alive() for reader in readers):
        raise MarkdownGitError("Git query streams did not close within the time limit")
    if failures:
        failure = failures[0]
        if isinstance(failure, MarkdownGitError):
            raise failure
        raise MarkdownGitError(
            f"Git query output could not be read ({_cause(failure)})"
        ) from failure
    if process.returncode not in accepted_exits:
        lines = diagnostics.decode("utf-8", errors="backslashreplace").splitlines()
        if lines and re.fullmatch(
            r"fatal: (?:detected dubious ownership in repository at '.+'|"
            r"unsafe repository \('.+' is owned by someone else\))",
            lines[0],
        ):
            raise MarkdownGitError(
                f"Git exited with status {process.returncode} because of dubious ownership. "
                "The checker disables global and system Git configuration. "
                "Use a checkout Git accepts without a safe.directory exception."
            )
        detail = f": {lines[-1][:500]}" if lines else ""
        raise MarkdownGitError(f"Git exited with status {process.returncode}{detail}")
    if reject_stderr and diagnostics:
        detail = diagnostics.decode("utf-8", errors="backslashreplace").splitlines()[-1][:500]
        raise MarkdownGitError(f"Git reported a diagnostic: {detail}")
    return bytes(output)


def safe_index_prefix(program: Path, trusted_root: Path) -> list[str]:
    """Verify a command-scoped override before any index query.

    Modern Git accepts false; older or unrecognized versions need an empty
    value so the override cannot become a hook filename. Verify the exact
    raw configuration value at the same root, as the retained inventory does.
    """
    version = run_git_query(program, trusted_root, ["--version"]).strip()
    match = re.fullmatch(rb"git version ([0-9]{1,9})\.([0-9]{1,9})(?:[. \t][^\r\n]*)?", version)
    modern = match is not None and tuple(map(int, match.groups())) >= (2, 36)
    value = "false" if modern else ""
    prefix = ["-c", f"core.fsmonitor={value}"]
    configured = run_git_query(
        program, trusted_root, [*prefix, "config", "-z", "--get", "core.fsmonitor"]
    )
    if configured != value.encode("ascii") + b"\0":
        raise MarkdownGitError("Git could not verify the command-scoped fsmonitor override")
    return prefix


_QueryKeywordArguments = TypedDict(
    "_QueryKeywordArguments",
    {
        "args": list[str],
        "index": NotRequired[Path | None],
        "accepted_exits": NotRequired[tuple[int, ...]],
        "reject_stderr": NotRequired[bool],
        "receive_stdout": NotRequired[Callable[[bytes], None] | None],
    },
)
_QUERY_IMPLEMENTATION_SIGNATURE = inspect.signature(_run_git_query, eval_str=False)
_LEGACY_QUERY_SIGNATURE = _QUERY_IMPLEMENTATION_SIGNATURE.replace(
    parameters=[
        parameter.replace(name="args") if parameter.name == "command_arguments" else parameter
        for parameter in _QUERY_IMPLEMENTATION_SIGNATURE.parameters.values()
    ]
)


@overload
def run_git_query(
    program: Path,
    trusted_root: Path,
    command_arguments: list[str],
    /,
    *,
    index: Path | None = None,
    accepted_exits: tuple[int, ...] = (0,),
    reject_stderr: bool = False,
    receive_stdout: Callable[[bytes], None] | None = None,
) -> bytes: ...


@overload
def run_git_query(
    program: Path,
    trusted_root: Path,
    **keyword_arguments: Unpack[_QueryKeywordArguments],
) -> bytes: ...


def run_git_query(*positional_arguments: object, **keyword_arguments: object) -> bytes:
    """Bind legacy Git-call keywords before starting any query work."""
    bound_arguments = _LEGACY_QUERY_SIGNATURE.bind(*positional_arguments, **keyword_arguments)
    bound_arguments.apply_defaults()
    return _run_git_query(
        bound_arguments.arguments["program"],
        bound_arguments.arguments["trusted_root"],
        bound_arguments.arguments["args"],
        index=bound_arguments.arguments["index"],
        accepted_exits=bound_arguments.arguments["accepted_exits"],
        reject_stderr=bound_arguments.arguments["reject_stderr"],
        receive_stdout=bound_arguments.arguments["receive_stdout"],
    )


run_git_query.__dict__["__signature__"] = _LEGACY_QUERY_SIGNATURE
