"""Interpret Git's bounded, NUL-delimited explicit Markdown inventories."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

INDEX_RECORD_LIMIT = 1024 * 1024
INDEX_SELECTION_LIMIT = 1024 * 1024
_STAGE_HEADER = re.compile(rb"([0-7]{6}) ([a-f0-9]{40}|[a-f0-9]{64}) ([0-3])")
_DIFF_STATUSES = frozenset({b"A", b"D", b"M", b"T", b"U", b"X", b"B"})
_SYMLINK_MODE = b"120000"


class MarkdownGitError(Exception):
    """Report a failed or unusable Git query as a classification error."""


@dataclass(frozen=True)
class IndexEntry:
    """One complete staged record without loss of pathname bytes or stage."""

    mode: bytes
    object_id: bytes
    stage: int

    @property
    def is_symlink(self) -> bool:
        """Report whether the index stored this stage as a symbolic link."""
        return self.mode == _SYMLINK_MODE


def _terminated_fields(output: bytes, source: str) -> list[bytes]:
    if not output:
        return []
    fields = output.split(b"\0")
    if fields[-1] != b"":
        raise MarkdownGitError(f"{source} returned an unterminated record")
    return fields[:-1]


class IndexEntryCollector:
    """Validate every staged record and retain all stages of matching names."""

    def __init__(self, matches: Callable[[bytes], bool]) -> None:
        self._matches = matches
        self._entries: dict[bytes, list[IndexEntry]] = {}
        self._pending = b""
        self._selected_bytes = 0

    def receive(self, chunk: bytes) -> None:
        """Process complete NUL-delimited records from the next stdout chunk."""
        records = (self._pending + chunk).split(b"\0")
        self._pending = records.pop()
        if len(self._pending) > INDEX_RECORD_LIMIT:
            raise MarkdownGitError("Git ls-files exceeded the one-MiB record limit")
        for record in records:
            if len(record) > INDEX_RECORD_LIMIT:
                raise MarkdownGitError("Git ls-files exceeded the one-MiB record limit")
            header, separator, name = record.partition(b"\t")
            match = _STAGE_HEADER.fullmatch(header)
            if match is None or not separator or not name:
                raise MarkdownGitError("Git ls-files returned a malformed staged entry")
            if self._matches(name):
                self._selected_bytes += len(record) + 1
                if self._selected_bytes > INDEX_SELECTION_LIMIT:
                    raise MarkdownGitError("Git ls-files exceeded the one-MiB selection limit")
                mode, object_id, stage = match.groups()
                self._entries.setdefault(name, []).append(IndexEntry(mode, object_id, int(stage)))

    def finish(self) -> dict[bytes, list[IndexEntry]]:
        """Return the selected records after confirming the final termination."""
        if self._pending:
            raise MarkdownGitError("Git ls-files returned an unterminated record")
        return self._entries


def parse_worktree_status(output: bytes) -> dict[bytes, list[bytes]]:
    """Read two-field name/status records with rename detection disabled."""
    fields = _terminated_fields(output, "Git diff-files")
    if len(fields) % 2:
        raise MarkdownGitError("Git diff-files returned an incomplete name/status record")
    results: dict[bytes, list[bytes]] = {}
    for status, name in zip(fields[::2], fields[1::2], strict=True):
        if status not in _DIFF_STATUSES or not name:
            raise MarkdownGitError("Git diff-files returned a malformed name/status record")
        results.setdefault(name, []).append(status)
    return results
