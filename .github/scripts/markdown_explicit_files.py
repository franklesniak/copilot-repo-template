"""Classify and check explicit Markdown files without reading skipped content."""

from __future__ import annotations

import inspect
import ntpath
import os
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, TextIO, TypedDict, Unpack

from markdown_checked_files import (
    CheckedFile,
    InputPathError,
    alias_key,
    open_checked_file,
    resolve_input,
    same_checked_entry,
)
from markdown_git_records import MarkdownGitError
from markdown_git_worktree import GitInventory, load_git_inventory

_PathDisplay = Callable[[str], str]
_ScanFile = Callable[[BinaryIO, str], Iterable[str]]


@dataclass
class _RequestedFile:
    spelling: str
    checked: CheckedFile | None = None
    key: bytes | None = None
    error: Exception | None = None


def _git_path(parts: tuple[str, ...]) -> bytes:
    component_path = "/".join(parts)
    if os.name == "nt":
        return component_path.encode("utf-8")
    return os.fsencode(component_path)


def _git_spelling(raw: bytes) -> str | None:
    try:
        spelling = raw.decode("utf-8") if os.name == "nt" else os.fsdecode(raw)
    except UnicodeDecodeError:
        # An unrelated malformed index name cannot name a valid Windows argument.
        return None
    if os.name == "nt" and "\\" in spelling:
        return None
    return spelling


def _index_aliases(entries: Iterable[bytes]) -> dict[tuple[str, ...], list[tuple[bytes, str]]]:
    aliases: dict[tuple[str, ...], list[tuple[bytes, str]]] = {}
    for raw in entries:
        if (spelling := _git_spelling(raw)) is not None:
            key = alias_key(tuple(spelling.split("/")))
            aliases.setdefault(key, []).append((raw, spelling))
    return aliases


def _selected_index_key(
    request: _RequestedFile,
    root: Path,
    aliases: dict[tuple[str, ...], list[tuple[bytes, str]]],
) -> bytes | None:
    checked = request.checked
    assert checked is not None and request.key is not None
    candidates: list[bytes] = []
    for raw, spelling in aliases.get(alias_key(checked.parts), []):
        try:
            possible = resolve_input(spelling, root)
        except InputPathError:
            # The candidate cannot participate if its lexical path is unavailable or unsafe.
            continue
        if same_checked_entry(root, checked, possible):
            candidates.append(raw)
    if len(candidates) > 1:
        raise InputPathError("more than one index spelling selects this filesystem entry")
    return candidates[0] if candidates else None


def _link_placeholders(
    requests: list[_RequestedFile], root: Path, inventory: GitInventory
) -> set[int]:
    aliases = (
        _index_aliases(inventory.entries)
        if any(row.error is None and row.key not in inventory.entries for row in requests)
        else {}
    )
    links: dict[int, bytes] = {}
    for position, request in enumerate(requests):
        if request.error is not None:
            continue
        key = request.key
        try:
            if key not in inventory.entries:
                key = _selected_index_key(request, root, aliases)
        except (InputPathError, OSError, ValueError) as error:
            request.error = error
            continue
        if key is not None and all(stage.is_symlink for stage in inventory.entries[key]):
            links[position] = key
    if not links:
        return set()
    _verify_link_paths(requests, links, root)
    changes = inventory.worktree_status(links.values())
    _verify_link_paths(requests, links, root)
    return {position for position, key in links.items() if b"T" not in changes.get(key, [])}


def _verify_link_paths(requests: list[_RequestedFile], links: dict[int, bytes], root: Path) -> None:
    for position, key in links.items():
        request = requests[position]
        original = request.checked
        assert original is not None
        current = resolve_input(request.spelling, root)
        if not original.status.st_ino or not os.path.samestat(original.status, current.status):
            raise MarkdownGitError("a selected checkout path changed during Git classification")
        if key != request.key:
            spelling = key.decode("utf-8") if os.name == "nt" else os.fsdecode(key)
            selected = resolve_input(spelling, root)
            if not same_checked_entry(root, current, selected):
                raise MarkdownGitError("a selected index alias changed during Git classification")


def _input_diagnostic(argument: str, error: Exception, display: _PathDisplay) -> str:
    path = display(argument) if argument else '""'
    if isinstance(error, InputPathError):
        component = (
            f" (component {display(error.component)})" if error.component is not None else ""
        )
        return f"{path}: {error!s}{component}"
    if isinstance(error, UnicodeEncodeError):
        return f"{path}: cannot represent this filename in the Git index at character {error.start + 1}"
    if isinstance(error, ValueError):
        return f"{path}: unable to read file ({type(error).__name__})"

    reason = (error.strerror or "I/O error") if isinstance(error, OSError) else str(error)
    return f"{path}: unable to read file ({type(error).__name__}: {display(reason)})"


def _safe_failure_summary(error: InputPathError | OSError | ValueError) -> str:
    """Keep known I/O and domain causes without exception-carried path or value text."""
    if isinstance(error, OSError):
        return f"{type(error).__name__}: {error.strerror or 'I/O error'}"
    if isinstance(error, ValueError):
        return type(error).__name__
    return str(error)


def _check_files(
    arguments: Sequence[str],
    trusted_root: Path,
    *,
    scan: _ScanFile,
    display: _PathDisplay,
    output_stream: TextIO,
    error_stream: TextIO,
) -> int:
    """Resolve and classify arguments before dispatching any checked content reader."""
    if not callable(getattr(Path, "is_junction", None)) or not callable(
        getattr(ntpath, "isreserved", None)
    ):
        print(
            "Explicit Markdown checks require Python with Path.is_junction and ntpath.isreserved.",
            file=error_stream,
            flush=True,
        )
        return 1
    if not arguments:
        print(
            "Explicit Markdown checks require at least one filename.", file=error_stream, flush=True
        )
        return 1

    entry_base = Path.cwd()
    inherited = os.environ.get("GIT_INDEX_FILE")
    requests: list[_RequestedFile] = []
    for argument in arguments:
        try:
            checked = resolve_input(argument, trusted_root)
            requests.append(_RequestedFile(argument, checked, _git_path(checked.parts)))
        except (InputPathError, OSError, ValueError) as error:
            requests.append(_RequestedFile(argument, error=error))

    skipped: set[int] = set()
    selected_names = {request.key for request in requests if request.key is not None}
    selected_aliases = {
        alias_key(request.checked.parts) for request in requests if request.checked is not None
    }

    def matches_index_name(raw: bytes) -> bool:
        if raw in selected_names:
            return True
        spelling = _git_spelling(raw)
        return spelling is not None and alias_key(tuple(spelling.split("/"))) in selected_aliases

    try:
        if selected_names:
            inventory = load_git_inventory(trusted_root, entry_base, inherited, matches_index_name)
            if inventory is not None:
                skipped = _link_placeholders(requests, trusted_root, inventory)
    except (InputPathError, MarkdownGitError, OSError, ValueError) as error:
        for request in requests:
            if request.error is not None:
                print(
                    _input_diagnostic(request.spelling, request.error, display),
                    file=error_stream,
                    flush=True,
                )
        if isinstance(error, ValueError):
            reason = type(error).__name__
        else:
            reason = (error.strerror or "I/O error") if isinstance(error, OSError) else str(error)
        if isinstance(error, OSError):
            reason = f"{type(error).__name__}: {reason}"
        print(
            f"Unable to classify explicit Markdown files: {display(reason)}",
            file=error_stream,
            flush=True,
        )
        return 1

    failed = False
    for index, request in enumerate(requests):
        if request.error is not None:
            print(
                _input_diagnostic(request.spelling, request.error, display),
                file=error_stream,
                flush=True,
            )
            failed = True
        elif index in skipped:
            print(
                f"{display(request.spelling)}: skipped checkout placeholder (Git index symbolic link)",
                file=error_stream,
                flush=True,
            )
        else:
            assert request.checked is not None
            output_failure: OSError | ValueError | None = None
            close_failure: InputPathError | OSError | ValueError | None = None
            try:
                with open_checked_file(trusted_root, request.checked) as content:
                    for finding in scan(content, request.spelling):
                        try:
                            print(finding, file=output_stream, flush=True)
                        except (OSError, ValueError) as error:
                            output_failure = error
                            break
                        failed = True
            except (InputPathError, OSError, ValueError) as error:
                if output_failure is None:
                    print(
                        _input_diagnostic(request.spelling, error, display),
                        file=error_stream,
                        flush=True,
                    )
                    failed = True
                else:
                    close_failure = error
            if output_failure is not None:
                diagnostic = (
                    f"Unable to write findings: {display(_safe_failure_summary(output_failure))}"
                )
                if close_failure is not None:
                    diagnostic += "; unable to close checked input: " + display(
                        _safe_failure_summary(close_failure)
                    )
                try:
                    print(diagnostic, file=error_stream, flush=True)
                except OSError, ValueError:
                    # An unusable diagnostic sink cannot replace the terminal output failure.
                    return 1
                return 1
    return int(failed)


_FileStreamKeywords = TypedDict("_FileStreamKeywords", {"stdout": TextIO, "stderr": TextIO})
_FILE_IMPLEMENTATION_SIGNATURE = inspect.signature(_check_files, eval_str=False)
_LEGACY_FILE_PARAMETER_NAMES = {"output_stream": "stdout", "error_stream": "stderr"}
_LEGACY_FILE_SIGNATURE = _FILE_IMPLEMENTATION_SIGNATURE.replace(
    parameters=[
        parameter.replace(name=_LEGACY_FILE_PARAMETER_NAMES.get(parameter.name, parameter.name))
        for parameter in _FILE_IMPLEMENTATION_SIGNATURE.parameters.values()
    ]
)


def check_files(
    arguments: Sequence[str],
    trusted_root: Path,
    *,
    scan: _ScanFile,
    display: _PathDisplay,
    **destination_streams: Unpack[_FileStreamKeywords],
) -> int:
    """Bind the existing stream keywords before classifying explicit files."""
    bound_arguments = _LEGACY_FILE_SIGNATURE.bind(
        arguments, trusted_root, scan=scan, display=display, **destination_streams
    )
    bound_arguments.apply_defaults()
    return _check_files(
        bound_arguments.arguments["arguments"],
        bound_arguments.arguments["trusted_root"],
        scan=bound_arguments.arguments["scan"],
        display=bound_arguments.arguments["display"],
        output_stream=bound_arguments.arguments["stdout"],
        error_stream=bound_arguments.arguments["stderr"],
    )


check_files.__dict__["__signature__"] = _LEGACY_FILE_SIGNATURE
