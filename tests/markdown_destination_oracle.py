"""Test-only destination model for the standalone GitHub Markdown component.

The component rules come from cmark-gfm 0.29.0.gfm.13, commit
587a12bb54d95ac37241377e6ddc93ea0e45439b, src/inlines.c lines 1064–1133
for destination lengths and lines 1174–1179 and 1591–1597 for caller offsets,
with character classes from src/cmark_ctype.c. The
standalone component leaves the optional depth limit to a separate change.
"""

import re
import string

_ANGLE_DESTINATION = re.compile(r"<(?:\\.|[^\\<>\n])*>", re.DOTALL)
_PLAIN_MARKER = re.compile(rf"\\[{re.escape(string.punctuation)}]|[() \t\r\n]")
_PLAIN_WHITESPACE = frozenset(" \t\r\n")


def destination_end(source: str, start: int = 0, *, reference_boundary: bool = False) -> int | None:
    """Return the absolute, exclusive destination end or None for refusal.

    The opening character at start selects the angle form. Its accepted span
    includes both delimiters. Plain form stops before the first ASCII Markdown
    whitespace or unmatched closing parenthesis. A closing parenthesis at
    start gives a valid zero-width match. The caller supplies the destination
    start after any component spacing and checks the remaining link syntax.

    Offsets index the original string, with its original line endings. For a
    reference at the physical end of the source, reference_boundary supplies
    a logical trailing delimiter. It can allow an end equal to len(source).
    An empty source suffix still refuses. An out-of-range start raises
    ValueError.

    This oracle models the component given its literal input buffer. The
    document parser presents LF for each physical line ending before it
    interprets components. The inventory restores the original line endings
    in the accepted raw targets.
    """
    if not 0 <= start <= len(source):
        raise ValueError(f"Destination start {start} is outside source of length {len(source)}")

    if start == len(source):
        return None

    if source[start] == "<":
        destination = _ANGLE_DESTINATION.match(source, start)
        if destination is None:
            return None
        end = destination.end()
        return end if end < len(source) or reference_boundary else None

    # Keep the preceding literal delimiters so each close can be checked
    # directly against its prefix, independently of the scanner's index.
    parentheses: list[str] = []
    for marker in _PLAIN_MARKER.finditer(source, start):
        token = marker[0]
        if token in _PLAIN_WHITESPACE:
            return marker.start() if marker.start() > start else None
        if token == ")" and parentheses.count("(") == parentheses.count(")"):
            return marker.start()
        if token in ("(", ")"):
            parentheses.append(token)

    return len(source) if reference_boundary else None
