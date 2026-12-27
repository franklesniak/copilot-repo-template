"""Acquire checked Markdown inputs through Windows directory handles."""

from __future__ import annotations

import ctypes
import msvcrt
import os
import stat
import sys
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from ctypes import wintypes
from pathlib import Path, PureWindowsPath
from typing import BinaryIO

from markdown_checked_files import CheckedFile, InputPathError, alias_key

# The dispatcher imports this module only on Windows, where these APIs exist.
assert sys.platform == "win32"

_FILE_READ_DATA = 0x0001
_FILE_TRAVERSE = 0x0020
_FILE_READ_ATTRIBUTES = 0x0080
_SYNCHRONIZE = 0x00100000
_SHARE_READ_WRITE_DELETE = 0x0007
_OPEN_EXISTING = 3
_FILE_OPEN = 1
_FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
_FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
_FILE_SYNCHRONOUS_INPUT_OUTPUT_NONALERT = 0x0020
_FILE_ATTRIBUTE_DIRECTORY = 0x0010
_FILE_ATTRIBUTE_REPARSE_POINT = 0x0400
_FILE_ATTRIBUTE_TAG_INFORMATION = 9
_FILE_TYPE_DISK = 1
_VOLUME_NAME_NT = 0x0002
_OBJECT_CASE_INSENSITIVE = 0x0040
_LOAD_LIBRARY_SEARCH_SYSTEM32 = 0x0800
_INVALID_HANDLE = ctypes.c_void_p(-1).value


class _UnicodeString(ctypes.Structure):
    _fields_ = [
        ("length", wintypes.USHORT),
        ("maximum_length", wintypes.USHORT),
        ("buffer", wintypes.LPWSTR),
    ]


class _ObjectAttributes(ctypes.Structure):
    _fields_ = [
        ("length", wintypes.ULONG),
        ("root_directory", wintypes.HANDLE),
        ("object_name", ctypes.POINTER(_UnicodeString)),
        ("attributes", wintypes.ULONG),
        ("security_descriptor", ctypes.c_void_p),
        ("security_quality_of_service", ctypes.c_void_p),
    ]


class _IoStatus(ctypes.Structure):
    # The initial NTSTATUS/pointer union occupies one pointer-width slot.
    _fields_ = [("status", ctypes.c_void_p), ("information", ctypes.c_size_t)]


class _FileAttributeTagInfo(ctypes.Structure):
    _fields_ = [("attributes", wintypes.DWORD), ("reparse_tag", wintypes.DWORD)]


class _WindowsFileApi:
    """Bind the documented native calls used by the read-only acquisition path."""

    def __init__(self) -> None:
        kernel = ctypes.WinDLL(
            "kernel32", use_last_error=True, winmode=_LOAD_LIBRARY_SEARCH_SYSTEM32
        )
        native = ctypes.WinDLL("ntdll", winmode=_LOAD_LIBRARY_SEARCH_SYSTEM32)
        self.create_file = kernel.CreateFileW
        self.create_file.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        ]
        self.create_file.restype = wintypes.HANDLE
        self.close_handle = kernel.CloseHandle
        self.close_handle.argtypes = [wintypes.HANDLE]
        self.close_handle.restype = wintypes.BOOL
        self.get_file_type = kernel.GetFileType
        self.get_file_type.argtypes = [wintypes.HANDLE]
        self.get_file_type.restype = wintypes.DWORD
        self.final_path = kernel.GetFinalPathNameByHandleW
        self.final_path.argtypes = [
            wintypes.HANDLE,
            wintypes.LPWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
        ]
        self.final_path.restype = wintypes.DWORD
        self.read_attributes = kernel.GetFileInformationByHandleEx
        self.read_attributes.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        self.read_attributes.restype = wintypes.BOOL
        self.native_create_file = native.NtCreateFile
        self.native_create_file.argtypes = [
            ctypes.POINTER(wintypes.HANDLE),
            wintypes.ULONG,
            ctypes.POINTER(_ObjectAttributes),
            ctypes.POINTER(_IoStatus),
            ctypes.c_void_p,
            wintypes.ULONG,
            wintypes.ULONG,
            wintypes.ULONG,
            wintypes.ULONG,
            ctypes.c_void_p,
            wintypes.ULONG,
        ]
        self.native_create_file.restype = wintypes.LONG
        self.native_status_to_windows_error = native.RtlNtStatusToDosError
        self.native_status_to_windows_error.argtypes = [wintypes.LONG]
        self.native_status_to_windows_error.restype = wintypes.ULONG

    def open_root(self, path: Path) -> int:
        """Acquire a handle for the trusted root itself."""
        handle = self.create_file(
            str(path),
            _FILE_TRAVERSE | _FILE_READ_ATTRIBUTES | _SYNCHRONIZE,
            _SHARE_READ_WRITE_DELETE,
            None,
            _OPEN_EXISTING,
            _FILE_FLAG_BACKUP_SEMANTICS | _FILE_FLAG_OPEN_REPARSE_POINT,
            None,
        )
        if handle == _INVALID_HANDLE or handle is None:
            raise ctypes.WinError(ctypes.get_last_error())
        return int(handle)

    def open_child(
        self, parent: int, component: str, *, directory: bool, metadata_only: bool = False
    ) -> int:
        """Open exactly one already validated component relative to its parent."""
        buffer = ctypes.create_unicode_buffer(component)
        maximum_length = ctypes.sizeof(buffer)
        if maximum_length > 0xFFFF:
            raise InputPathError("Windows path component is too long", component)
        name = _UnicodeString(
            maximum_length - ctypes.sizeof(ctypes.c_wchar),
            maximum_length,
            ctypes.cast(buffer, wintypes.LPWSTR),
        )
        attributes = _ObjectAttributes(
            ctypes.sizeof(_ObjectAttributes),
            parent,
            ctypes.pointer(name),
            _OBJECT_CASE_INSENSITIVE,
            None,
            None,
        )
        status = _IoStatus()
        handle = wintypes.HANDLE()
        access = _FILE_TRAVERSE if directory else (0 if metadata_only else _FILE_READ_DATA)
        native_status_code = self.native_create_file(
            ctypes.byref(handle),
            access | _FILE_READ_ATTRIBUTES | _SYNCHRONIZE,
            ctypes.byref(attributes),
            ctypes.byref(status),
            None,
            0,
            _SHARE_READ_WRITE_DELETE,
            _FILE_OPEN,
            _FILE_FLAG_OPEN_REPARSE_POINT | _FILE_SYNCHRONOUS_INPUT_OUTPUT_NONALERT,
            None,
            0,
        )
        if native_status_code < 0:
            raise ctypes.WinError(self.native_status_to_windows_error(native_status_code))
        if handle.value is None:
            raise InputPathError("Windows returned no file handle", component)
        return handle.value

    def validate(self, handle: int, component: str | None, *, directory: bool) -> None:
        """Refuse reparse points and verify the requested disk-object type."""
        attributes = _FileAttributeTagInfo()
        if not self.read_attributes(
            handle,
            _FILE_ATTRIBUTE_TAG_INFORMATION,
            ctypes.byref(attributes),
            ctypes.sizeof(attributes),
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        if attributes.attributes & _FILE_ATTRIBUTE_REPARSE_POINT:
            raise InputPathError("reparse points are not allowed", component)
        is_directory = bool(attributes.attributes & _FILE_ATTRIBUTE_DIRECTORY)
        if directory != is_directory or self.get_file_type(handle) != _FILE_TYPE_DISK:
            raise InputPathError("opened object has the wrong filesystem type", component)

    def normalized_parts(self, handle: int) -> tuple[str, ...]:
        """Read the normalized, case-preserved name from this opened handle."""
        capacity = 260
        buffer = ctypes.create_unicode_buffer(capacity)
        length = self.final_path(handle, buffer, capacity, _VOLUME_NAME_NT)
        if not length:
            raise ctypes.WinError(ctypes.get_last_error())
        if length >= capacity:
            capacity = length + 1
            buffer = ctypes.create_unicode_buffer(capacity)
            length = self.final_path(handle, buffer, capacity, _VOLUME_NAME_NT)
            if not length:
                raise ctypes.WinError(ctypes.get_last_error())
            if length >= capacity:
                raise InputPathError("Windows normalized entry name changed during discovery")
        return PureWindowsPath(buffer.value).parts


@contextmanager
def _windows_root(windows_file_operations: _WindowsFileApi, trusted_root: Path) -> Iterator[int]:
    directory = windows_file_operations.open_root(trusted_root)
    try:
        windows_file_operations.validate(directory, None, directory=True)
        yield directory
    finally:
        windows_file_operations.close_handle(directory)


@contextmanager
def _checked_descriptor(
    windows_file_operations: _WindowsFileApi,
    root_handle: int,
    checked: CheckedFile,
    *,
    metadata_only: bool,
) -> Iterator[int]:
    *directories, filename = checked.parts
    directory = root_handle
    with ExitStack() as parents:
        for component in directories:
            directory = windows_file_operations.open_child(directory, component, directory=True)
            parents.callback(windows_file_operations.close_handle, directory)
            windows_file_operations.validate(directory, component, directory=True)
        with ExitStack() as file_handle:
            handle = windows_file_operations.open_child(
                directory, filename, directory=False, metadata_only=metadata_only
            )
            file_handle.callback(windows_file_operations.close_handle, handle)
            windows_file_operations.validate(handle, filename, directory=False)
            descriptor = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
            file_handle.pop_all()
        try:
            opened = os.fstat(descriptor)
            if not stat.S_ISREG(opened.st_mode):
                raise InputPathError("opened input is not a regular file", filename)
            if not os.path.samestat(checked.status, opened):
                raise InputPathError("file changed between resolution and acquisition", filename)
            yield descriptor
        finally:
            os.close(descriptor)


@contextmanager
def open_checked_windows(trusted_root: Path, checked: CheckedFile) -> Iterator[BinaryIO]:
    """Use a checked directory handle at each level below the trusted root.

    Each open uses one component and verifies the returned object before any
    child access. A handle stays bound to the directory it opened. Root and
    ancestors are trusted, and a replacement before a subsequent root open
    can select a different root. This read-only operation checks the opened
    file identity without recording an earlier identity for the root.
    """
    windows_file_operations = _WindowsFileApi()
    with (
        _windows_root(windows_file_operations, trusted_root) as directory,
        _checked_descriptor(
            windows_file_operations, directory, checked, metadata_only=False
        ) as descriptor,
        os.fdopen(descriptor, "rb", closefd=False) as stream,
    ):
        yield stream


def same_entry_windows(trusted_root: Path, left: CheckedFile, right: CheckedFile) -> bool:
    """Compare actual entry spellings and object IDs from guarded open handles."""
    windows_file_operations = _WindowsFileApi()
    with _windows_root(windows_file_operations, trusted_root) as directory:
        root_name = windows_file_operations.normalized_parts(directory)
        with (
            _checked_descriptor(
                windows_file_operations, directory, left, metadata_only=True
            ) as left_descriptor,
            _checked_descriptor(
                windows_file_operations, directory, right, metadata_only=True
            ) as right_descriptor,
        ):
            left_opened = os.fstat(left_descriptor)
            right_opened = os.fstat(right_descriptor)
            if not left_opened.st_ino or not right_opened.st_ino:
                raise InputPathError("Windows did not provide a usable file identity")
            if not os.path.samestat(left_opened, right_opened):
                return False
            left_name = windows_file_operations.normalized_parts(
                msvcrt.get_osfhandle(left_descriptor)
            )
            right_name = windows_file_operations.normalized_parts(
                msvcrt.get_osfhandle(right_descriptor)
            )
            if any(name[: len(root_name)] != root_name for name in (left_name, right_name)):
                raise InputPathError("opened entry name did not match the checked root")
            left_relative = left_name[len(root_name) :]
            right_relative = right_name[len(root_name) :]
            return (
                left_relative == right_relative
                and alias_key(left_relative) == alias_key(left.parts)
                and alias_key(right_relative) == alias_key(right.parts)
            )
