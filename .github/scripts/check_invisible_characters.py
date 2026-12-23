"""Check explicit Markdown files for disallowed invisible Unicode characters.

The script's repository root and its ancestors are trusted. The shared
input resolver checks each lexical component below that root. Checked file
acquisition verifies no-follow handles or descriptors before content is read.
This scanner reports to its caller, and records no earlier root identity.

From the repository root, run Python 3.14 or 3.15 with this script and each
changed filename. Every argument is literal, including leading hyphens.
The ordinary managed hook selects Python 3.14; the required path APIs first
coexist in Python 3.13, which is an API floor, not a wider compatibility claim.
No product Python module, pytest or PyYAML is required. Git on PATH is required
when this root has its own .git entry. An archive without that entry checks
explicit files without Git and never borrows a parent worktree's index.
Git queries time out after 30 seconds. The staged index stream is limited to
64 MiB, with a 1 MiB limit on each record and all retained records combined.
Other Git output, including diagnostics, is limited to 1 MiB per stream.
The offline property and emoji tables are pinned to Unicode 17 independently
of the runtime unicodedata database; the portable test entry reports its version.
"""

from __future__ import annotations

import sys
import unicodedata
from bisect import bisect_right
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from io import TextIOWrapper
from pathlib import Path
from typing import BinaryIO

from invisible_unicode_data import BASIC_EMOJI_FE0F_BASES, DEFAULT_IGNORABLE_RANGES
from markdown_explicit_files import check_files

_PROHIBITED_CATEGORIES = frozenset({"Cf", "Co", "Cs", "Zl", "Zp", "Cc"})
_ALLOWED_CONTROLS = frozenset({"\t", "\n", "\r"})
_VARIATION_SELECTOR_16 = "\ufe0f"
_REMEDY = "Remove the literal character or show its code point and name or a visible escape. "
_GUIDE = (
    "If your documentation writing guide includes the Invisible characters rule, "
    "see that rule for details."
)


@dataclass(frozen=True)
class UnicodePolicy:
    """Offline Unicode properties used with the active runtime categories."""

    range_starts: tuple[int, ...]
    range_ends: tuple[int, ...]
    emoji_bases: frozenset[int]

    def is_default_ignorable(self, code_point: int) -> bool:
        """Return membership in the pinned Unicode default-ignorable ranges."""
        index = bisect_right(self.range_starts, code_point) - 1
        return index >= 0 and code_point <= self.range_ends[index]


def load_unicode_policy() -> UnicodePolicy:
    """Load the shipped Unicode 17.0 property and emoji sequence tables."""
    return UnicodePolicy(
        range_starts=tuple(start for start, _ in DEFAULT_IGNORABLE_RANGES),
        range_ends=tuple(end for _, end in DEFAULT_IGNORABLE_RANGES),
        emoji_bases=frozenset(BASIC_EMOJI_FE0F_BASES),
    )


def escape_filename(name: str, policy: UnicodePolicy) -> str:
    """Render a file name on one line without invisible display characters."""
    parts: list[str] = []
    for char in name:
        point = ord(char)
        if char == "\\":
            parts.append("\\\\")
        elif unicodedata.category(char) in _PROHIBITED_CATEGORIES or policy.is_default_ignorable(
            point
        ):
            parts.append(f"\\u{point:04X}" if point <= 0xFFFF else f"\\U{point:08X}")
        else:
            parts.append(char)
    return "".join(parts)


@dataclass(frozen=True)
class CharacterFinding:
    """A rejected code point and its position in the original source."""

    character: str
    line: int
    column: int
    category: str
    property_only: bool

    def format(self, displayed_path: str) -> str:
        """Render the finding for a path that has already been escaped."""
        name = unicodedata.name(self.character, None)
        if name is None:
            description = f" (Unicode category {self.category}, no character name)"
        else:
            description = f" {name} (Unicode category {self.category})"
        property_note = "Rejected by Default_Ignorable_Code_Point. " if self.property_only else ""
        bom_note = (
            "Save the file as UTF-8 without a byte order mark. "
            if self.character == "\ufeff" and (self.line, self.column) == (1, 1)
            else ""
        )
        return (
            f"{displayed_path}:{self.line}:{self.column}: invisible character "
            f"U+{ord(self.character):04X}{description}; "
            f"{property_note}{_REMEDY}{bom_note}{_GUIDE}"
        )


def iter_findings(text: str, policy: UnicodePolicy) -> Iterator[CharacterFinding]:
    """Yield a distinct finding for each prohibited character in source order."""
    line = column = 1
    previous = ""
    for char in text:
        if char == "\r":
            line += 1
            column = 1
        elif char == "\n":
            if previous != "\r":
                line += 1
            column = 1
        else:
            category = unicodedata.category(char)
            rejected_category = category in _PROHIBITED_CATEGORIES and char not in _ALLOWED_CONTROLS
            rejected_property = policy.is_default_ignorable(ord(char))
            allowed_selector = (
                char == _VARIATION_SELECTOR_16
                and bool(previous)
                and ord(previous) in policy.emoji_bases
            )
            if (rejected_category or rejected_property) and not allowed_selector:
                yield CharacterFinding(char, line, column, category, not rejected_category)
            column += 1
        previous = char


def scan_bytes(content: bytes, filename: str, policy: UnicodePolicy) -> Iterator[str]:
    """Decode strict UTF-8, preserving the BOM, and report visible diagnostics."""
    displayed_path = escape_filename(filename, policy)
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError as error:
        yield f"{displayed_path}: invalid UTF-8 at byte offset {error.start}: {error.reason}"
        return
    for finding in iter_findings(text, policy):
        yield finding.format(displayed_path)


def main(argv: Sequence[str] | None = None) -> int:
    """Check literal file arguments beneath the trusted detector installation root."""
    arguments = sys.argv[1:] if argv is None else argv
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, TextIOWrapper):
            stream.reconfigure(errors="backslashreplace")
    policy = load_unicode_policy()

    def scan(stream: BinaryIO, filename: str) -> Iterator[str]:
        yield from scan_bytes(stream.read(), filename, policy)

    return check_files(
        arguments,
        Path(__file__).resolve().parents[2],
        scan=scan,
        display=lambda value: escape_filename(value, policy),
        stdout=sys.stdout,
        stderr=sys.stderr,
    )


if __name__ == "__main__":
    raise SystemExit(main())
