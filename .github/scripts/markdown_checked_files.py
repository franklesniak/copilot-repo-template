"""Resolve explicit Markdown hook inputs below a trusted repository root."""

from __future__ import annotations

import errno
import ntpath
import os
import re
import stat
import sys
import unicodedata
from collections.abc import Iterator
from contextlib import AbstractContextManager, ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

_NO_ENTRY_ERROR_NUMBERS = frozenset({errno.ELOOP, errno.ENAMETOOLONG})
_WINDOWS_INVALID_NAME = 123


class InputPathError(Exception):
    """Explain why an explicit path cannot be checked.

    Drive spellings such as C:docs/a.md and docs/D:/a.md are refused on Windows.
    A colon in a POSIX relative component does not introduce a drive.
    """

    def __init__(self, message: str, component: str | None = None) -> None:
        super().__init__(message)
        self.component = component


@dataclass(frozen=True)
class CheckedFile:
    """A regular file observed below the trusted root during argument resolution."""

    parts: tuple[str, ...]
    resolved: Path
    status: os.stat_result


def alias_key(parts: tuple[str, ...]) -> tuple[str, ...]:
    """Use case and canonical equivalence only to shortlist possible native aliases."""
    return tuple(
        unicodedata.normalize("NFD", unicodedata.normalize("NFD", part).casefold())
        for part in parts
    )


def _components(argument: str) -> tuple[str, ...]:
    if not argument:
        raise InputPathError("empty filename")
    if os.name == "nt":
        if ntpath.splitdrive(argument)[0]:
            raise InputPathError("drive-qualified paths are not allowed", argument)
        if argument.startswith(("/", "\\")):
            raise InputPathError("rooted paths are not allowed")
        raw_parts = re.split(r"[/\\]", argument)
        for component in raw_parts:
            if ntpath.splitdrive(component)[0]:
                raise InputPathError("drive-qualified components are not allowed", component)
            if ":" in component or (
                component not in {"", ".", ".."} and ntpath.isreserved(component)
            ):
                raise InputPathError(
                    "Windows-reserved name. Use a Windows-safe Git name or a POSIX host "
                    "that can address this spelling",
                    component,
                )
    else:
        if argument.startswith("/"):
            raise InputPathError("absolute paths are not allowed")
        raw_parts = argument.split("/")
    if ".." in raw_parts:
        raise InputPathError("parent traversal is not allowed", "..")
    if raw_parts[-1] in {"", "."}:
        raise InputPathError("a regular file is required")
    return tuple(part for part in raw_parts if part not in {"", "."})


def _status(path: Path, component: str) -> os.stat_result:
    try:
        return os.lstat(path)
    except (FileNotFoundError, NotADirectoryError, ValueError) as error:
        raise InputPathError("no filesystem entry", component) from error
    except OSError as error:
        if (
            error.errno in _NO_ENTRY_ERROR_NUMBERS
            or getattr(error, "winerror", None) == _WINDOWS_INVALID_NAME
        ):
            raise InputPathError("no filesystem entry", component) from error
        raise


def resolve_input(argument: str, trusted_root: Path) -> CheckedFile:
    """Check each lexical component and resolved containment below the trusted root.

    C:docs/a.md and docs/D:/a.md are drive spellings on Windows. A relative
    component containing a colon on POSIX still uses ordinary file checks.
    The root and its ancestors are trusted. Content acquisition must separately
    verify the handles or descriptors opened below that root before bytes are read.
    """
    parts = _components(argument)
    candidate = trusted_root
    status: os.stat_result | None = None
    for index, component in enumerate(parts):
        candidate = candidate / component
        status = _status(candidate, component)
        if stat.S_ISLNK(status.st_mode) or candidate.is_junction():
            raise InputPathError("symbolic links and junctions are not allowed", component)
        last = index == len(parts) - 1
        if last and not stat.S_ISREG(status.st_mode):
            raise InputPathError("a regular file is required", component)
        if not last and not stat.S_ISDIR(status.st_mode):
            raise InputPathError("a directory is required for this path component", component)
    resolved = candidate.resolve(strict=True)
    if not resolved.is_relative_to(trusted_root):
        raise InputPathError("resolved path is outside the trusted repository root")
    assert status is not None
    return CheckedFile(parts, resolved, status)


def _posix_open_flags() -> tuple[int, int, int]:
    """Require every native flag used by the no-follow descriptor reader."""
    values: list[int] = []
    for name in ("O_DIRECTORY", "O_NOFOLLOW", "O_NONBLOCK"):
        value = getattr(os, name, None)
        if not isinstance(value, int):
            raise InputPathError("descriptor-relative no-follow file acquisition is unavailable")
        values.append(value)
    return values[0], values[1], values[2]


@contextmanager
def open_checked_posix(trusted_root: Path, checked: CheckedFile) -> Iterator[BinaryIO]:
    """Acquire the checked regular file using descriptor-relative no-follow opens.

    The root and its ancestors are trusted. Each child is opened relative to
    the descriptor of its parent. That descriptor stays bound to the directory
    it opened. A replacement before a later root open can select a different
    root. This read-only operation records the checked file's identity and does
    not maintain a separate earlier root identity.
    """
    directory_only, no_follow, nonblocking = _posix_open_flags()
    if os.open not in os.supports_dir_fd:
        raise InputPathError("descriptor-relative no-follow file acquisition is unavailable")

    directory_flags = os.O_RDONLY | directory_only | no_follow
    regular_flags = os.O_RDONLY | no_follow | nonblocking
    *directories, filename = checked.parts
    with ExitStack() as stack:
        current = os.open(trusted_root, directory_flags)
        stack.callback(os.close, current)
        for directory in directories:
            current = os.open(directory, directory_flags, dir_fd=current)
            stack.callback(os.close, current)
        descriptor = os.open(filename, regular_flags, dir_fd=current)
        try:
            current_status = os.fstat(descriptor)
            if not stat.S_ISREG(current_status.st_mode):
                raise InputPathError("opened input is not a regular file", filename)
            if not os.path.samestat(checked.status, current_status):
                raise InputPathError("file changed between resolution and acquisition", filename)
            stream = os.fdopen(descriptor, "rb")
        except BaseException:
            os.close(descriptor)
            raise
        with stream:
            yield stream


def open_checked_file(trusted_root: Path, checked: CheckedFile) -> AbstractContextManager[BinaryIO]:
    """Open the checked input with the native no-follow acquisition mechanism."""
    if sys.platform == "win32":
        from markdown_checked_windows import open_checked_windows

        return open_checked_windows(trusted_root, checked)
    return open_checked_posix(trusted_root, checked)


def _posix_entry_name(parent: int, spelling: str, opened: os.stat_result) -> str:
    """Identify the actual directory entry selected by the checked descriptor."""
    names = os.listdir(parent)
    if spelling in names:
        if os.path.samestat(os.lstat(spelling, dir_fd=parent), opened):
            return spelling
        raise InputPathError("filesystem entry changed during name comparison", spelling)

    candidates: list[str] = []
    for name in names:
        try:
            observed = os.lstat(name, dir_fd=parent)
        except FileNotFoundError:
            continue
        if os.path.samestat(observed, opened):
            candidates.append(name)
    if len(candidates) != 1:
        raise InputPathError("filesystem directory entry identity is ambiguous", spelling)
    return candidates[0]


def _checked_posix_entry_parts(root_descriptor: int, checked: CheckedFile) -> tuple[str, ...]:
    """Report actual case-preserved components from guarded directory lookups."""
    names: list[str] = []
    current = root_descriptor
    directory_only, no_follow, nonblocking = _posix_open_flags()
    *parents, leaf = checked.parts
    with ExitStack() as stack:
        for position, spelling in enumerate((*parents, leaf)):
            is_directory = position < len(parents)
            flags = directory_only if is_directory else nonblocking
            observed = os.lstat(spelling, dir_fd=current)
            if (
                is_directory
                and not stat.S_ISDIR(observed.st_mode)
                or not is_directory
                and not stat.S_ISREG(observed.st_mode)
            ):
                raise InputPathError("filesystem entry changed during name comparison", spelling)
            descriptor = os.open(spelling, os.O_RDONLY | no_follow | flags, dir_fd=current)
            stack.callback(os.close, descriptor)
            opened = os.fstat(descriptor)
            if not opened.st_ino:
                raise InputPathError("POSIX did not provide a usable file identity", spelling)
            if not os.path.samestat(opened, observed):
                raise InputPathError("filesystem entry changed during name comparison", spelling)
            if not is_directory and not os.path.samestat(opened, checked.status):
                raise InputPathError(
                    "file changed between resolution and name comparison", spelling
                )
            names.append(_posix_entry_name(current, spelling, opened))
            current = descriptor
    return tuple(names)


def same_checked_entry(trusted_root: Path, left: CheckedFile, right: CheckedFile) -> bool:
    """Prove both lexical names selected one actual entry under the same live root."""
    if not left.status.st_ino or not right.status.st_ino:
        raise InputPathError("filesystem did not provide a usable file identity")
    if not os.path.samestat(left.status, right.status):
        return False
    if sys.platform == "win32":
        from markdown_checked_windows import same_entry_windows

        return same_entry_windows(trusted_root, left, right)

    if os.listdir not in os.supports_fd or os.open not in os.supports_dir_fd:
        raise InputPathError("descriptor-relative directory entry proof is unavailable")
    with ExitStack() as stack:
        directory_only, no_follow, _ = _posix_open_flags()
        descriptor = os.open(trusted_root, os.O_RDONLY | directory_only | no_follow)
        stack.callback(os.close, descriptor)
        left_actual = _checked_posix_entry_parts(descriptor, left)
        right_actual = _checked_posix_entry_parts(descriptor, right)
        return (
            left_actual == right_actual
            and alias_key(left_actual) == alias_key(left.parts)
            and alias_key(right_actual) == alias_key(right.parts)
        )
