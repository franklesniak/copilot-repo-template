"""Interpret Git's bounded, NUL-delimited explicit Markdown inventories."""

from __future__ import annotations

import re
from dataclasses import dataclass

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


def parse_index_entries(output: bytes) -> dict[bytes, list[IndexEntry]]:
    """Read all staged modes and object identities for each exact raw name."""
    entries: dict[bytes, list[IndexEntry]] = {}
    for record in _terminated_fields(output, "Git ls-files"):
        header, separator, name = record.partition(b"\t")
        match = _STAGE_HEADER.fullmatch(header)
        if match is None or not separator or not name:
            raise MarkdownGitError("Git ls-files returned a malformed staged entry")
        mode, object_id, stage = match.groups()
        entries.setdefault(name, []).append(IndexEntry(mode, object_id, int(stage)))
    return entries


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
