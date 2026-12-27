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

import inspect
import sys
import unicodedata
from bisect import bisect_right
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from io import TextIOWrapper
from pathlib import Path
from typing import BinaryIO, TypedDict, Unpack, overload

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
    for character in name:
        point = ord(character)
        if character == "\\":
            parts.append("\\\\")
        elif unicodedata.category(
            character
        ) in _PROHIBITED_CATEGORIES or policy.is_default_ignorable(point):
            parts.append(f"\\u{point:04X}" if point <= 0xFFFF else f"\\U{point:08X}")
        else:
            parts.append(character)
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
        byte_order_mark_note = (
            "Save the file as UTF-8 without a byte order mark. "
            if self.character == "\ufeff" and (self.line, self.column) == (1, 1)
            else ""
        )
        return (
            f"{displayed_path}:{self.line}:{self.column}: invisible character "
            f"U+{ord(self.character):04X}{description}; "
            f"{property_note}{_REMEDY}{byte_order_mark_note}{_GUIDE}"
        )


def iter_findings(text: str, policy: UnicodePolicy) -> Iterator[CharacterFinding]:
    """Yield a distinct finding for each prohibited character in source order."""
    line = column = 1
    previous = ""
    for character in text:
        if character == "\r":
            line += 1
            column = 1
        elif character == "\n":
            if previous != "\r":
                line += 1
            column = 1
        else:
            category = unicodedata.category(character)
            rejected_category = (
                category in _PROHIBITED_CATEGORIES and character not in _ALLOWED_CONTROLS
            )
            rejected_property = policy.is_default_ignorable(ord(character))
            allowed_selector = (
                character == _VARIATION_SELECTOR_16
                and bool(previous)
                and ord(previous) in policy.emoji_bases
            )
            if (rejected_category or rejected_property) and not allowed_selector:
                yield CharacterFinding(character, line, column, category, not rejected_category)
            column += 1
        previous = character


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


def _main(argument_values: Sequence[str] | None = None) -> int:
    """Check literal file arguments beneath the trusted detector installation root."""
    arguments = sys.argv[1:] if argument_values is None else argument_values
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


_MainKeywordArguments = TypedDict(
    "_MainKeywordArguments", {"argv": Sequence[str] | None}, total=False
)
_MAIN_IMPLEMENTATION_SIGNATURE = inspect.signature(_main, eval_str=False)
_LEGACY_MAIN_SIGNATURE = _MAIN_IMPLEMENTATION_SIGNATURE.replace(
    parameters=[
        parameter.replace(name="argv") if parameter.name == "argument_values" else parameter
        for parameter in _MAIN_IMPLEMENTATION_SIGNATURE.parameters.values()
    ]
)


@overload
def main(argument_values: Sequence[str] | None, /) -> int: ...


@overload
def main(**keyword_arguments: Unpack[_MainKeywordArguments]) -> int: ...


def main(*positional_arguments: object, **keyword_arguments: object) -> int:
    """Bind the public call before checking literal Markdown operands."""
    bound_arguments = _LEGACY_MAIN_SIGNATURE.bind(*positional_arguments, **keyword_arguments)
    bound_arguments.apply_defaults()
    return _main(bound_arguments.arguments["argv"])


main.__dict__["__signature__"] = _LEGACY_MAIN_SIGNATURE


if __name__ == "__main__":
    exit_status = main()
    for standard_stream in (sys.stdout, sys.stderr):
        try:
            standard_stream.flush()
        except OSError, ValueError:
            # Assess each sink after checked cleanup; preserve a terminal failure independently.
            exit_status = 1
            try:
                standard_stream.close()
            except OSError, ValueError:
                # Closing can repeat the terminal buffered-write failure.
                pass
    raise SystemExit(exit_status)
