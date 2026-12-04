"""Plan and verify scoped changes to the first-adoption checklist."""

from __future__ import annotations

import hashlib
import os
import re
import stat
from codecs import BOM_UTF8
from collections.abc import Callable
from dataclasses import asdict, dataclass, fields, replace
from datetime import UTC, date, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal, cast
from uuid import UUID, uuid4

from first_adoption_state import DEFAULT_ADOPTION_TODO_PATH
from template_sync_materialization_helpers import (
    LIST_MARKER_RE,
    MARKDOWN_FENCE_CONTEXT,
    MarkdownFence,
    TemplateSyncMaterializationError,
    active_fence_content,
    classify_repository_file,
    consume_blockquote_prefix,
    line_body,
    line_is_outside_list_item,
    markdown_lines,
    os_error_summary,
    parse_fence_close_from_content,
    parse_fence_open_from_content,
    parse_markdown_fence_open,
    resolve_safe_repository_target_path,
)

CHECKLIST_CHANGE_MECHANISM = "first-adoption-checklist-insert"
CHECKLIST_TITLE = "# Repository Initialization Checklist"
_INLINE_MARKER = re.compile(r"<!--|`+")
_RAW_HTML_BLOCK_START = re.compile(
    r"[ \t]*(?:>[ \t]*|(?:[-+*]|[0-9]{1,9}[.)])[ \t]+)*"
    r"<(?:/?[A-Za-z][A-Za-z0-9-]*(?=[ \t\v\f>]|/>|$)|\?|![A-Za-z]|!\[CDATA\[)"
)
_BARE_LIST_MARKER = re.compile(r" {0,3}(?:[-+*]|[0-9]{1,9}[.)]) *")
_THEMATIC_BREAK = re.compile(r" {0,3}([-*_])(?: *\1){2,} *")
_REFERENCE_LABEL_PART = r"(?:\\[^\n]|\\(?=\n)|[^\[\]\\])"
_REFERENCE_DEFINITION = re.compile(rf" {{0,3}}\[(?P<label>{_REFERENCE_LABEL_PART}+)\]:")
_OPEN_REFERENCE_LABEL = re.compile(rf" {{0,3}}\[{_REFERENCE_LABEL_PART}*\\?")
_REFERENCE_LABEL_CONTINUATION = re.compile(rf"{_REFERENCE_LABEL_PART}*\\?")
_REFERENCE_LABEL_END = re.compile(rf"{_REFERENCE_LABEL_PART}*\]:")
_REFERENCE_HTML_TAG = re.compile(
    r" {0,3}</?(address|article|aside|base|basefont|blockquote|body|caption|center|col|"
    r"colgroup|dd|details|dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer|form|frame|"
    r"frameset|h[1-6]|head|header|hr|html|iframe|legend|li|link|main|menu|menuitem|nav|noframes|"
    r"ol|optgroup|option|p|param|search|section|source|summary|table|tbody|td|tfoot|th|thead|title|"
    r"tr|track|ul)(?![A-Za-z0-9-])",
    re.IGNORECASE | re.ASCII,
)
_REFERENCE_LOWER_DECLARATION = re.compile(r" {0,3}<![a-z]")
_REFERENCE_ANGLE_DESTINATION = r"<(?:\\[<>\\]|\\(?![<>\\])|[^<>\\])*>"
_REFERENCE_DESTINATION = re.compile(_REFERENCE_ANGLE_DESTINATION + r"|(?!<)[^\x00-\x20\x7f]+")
_GFM_REFERENCE_DESTINATION = re.compile(_REFERENCE_ANGLE_DESTINATION + r"|(?!<)[^\x00 \t\r\n]+")
_REFERENCE_TITLE_BLOCK_OPENER = re.compile(r" {0,3}(?:>|<!--|<\?|<!\[CDATA\[|<![A-Z])")
_REFERENCE_RAW_TAG = re.compile(r" {0,3}<(?:script|pre|style|textarea)", re.IGNORECASE | re.ASCII)
_REFERENCE_PARENTHESIS = re.compile(r"\\[\\()]|[()]")
_REFERENCE_TITLE_CLOSERS = {
    '"': re.compile(r'(?:\\.|[^"\\])*"'),
    "'": re.compile(r"(?:\\.|[^'\\])*'"),
    "(": re.compile(r"(?:\\.|[^()\\])*\)"),
}
_TABLE_CELL_SEPARATOR = re.compile(r"(?<!\\)\|")
_TABLE_ALIGNMENT_CELL = re.compile(r":?-+:?")
_JAVASCRIPT_WHITESPACE = (
    " \t\n\r\v\f\xa0\u1680\u2000\u2001\u2002\u2003"
    "\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
)
_RAW_HTML_JS_SPACE_TAG = re.compile(
    r"[ \t]*(?:>[ \t]*|(?:[-+*]|[0-9]{1,9}[.)])[ \t]+)*"
    r"(?P<opener></?[A-Za-z][A-Za-z0-9-]*)"
    rf"(?=[{re.escape(_JAVASCRIPT_WHITESPACE)}])"
)
# Character classes can overlap when a space can also belong to an unquoted value.
# Share each grammar state at each input position, so no parse is revisited.
_HTML_TAG_END = ((">", "ended"), ("/", "slash"))
_HTML_TAG_SPACE = ("space", "between")
_HTML_TAG_VALUE_END = (_HTML_TAG_SPACE, *_HTML_TAG_END)
_HTML_TAG_TRANSITIONS = {
    "between": (_HTML_TAG_SPACE, ("name_start", "name"), *_HTML_TAG_END),
    "name": (
        ("name_continue", "name"),
        ("=", "before_value"),
        ("space", "after_name"),
        *_HTML_TAG_VALUE_END,
    ),
    "after_name": (("space", "after_name"), ("=", "before_value")),
    "before_value": (("space", "before_value"), ("'", "single"), ('"', "double"), ("bare", "bare")),
    "single": (("non_single", "single"), ("'", "after_value")),
    "double": (("non_double", "double"), ('"', "after_value")),
    "bare": (("bare", "bare"), *_HTML_TAG_VALUE_END),
    "after_value": _HTML_TAG_VALUE_END,
    "slash": ((">", "ended"),),
    "ended": (("space", "ended"),),
}
_NEIGHBORING_SECTION = re.compile(r" {0,3}#{1,2}(?:[ \t]+|$)")
_ATX_HEADING = re.compile(r" {0,3}#{1,6}(?:[ \t]+|$)")
_SETEXT_UNDERLINE = re.compile(r" {0,3}(?:=+|-+)[ \t]*")
_SETEXT_LIKE_CONTINUATION = re.compile(r" {0,3}(?:=+|--) *")
_UNRESOLVED_ATX = re.compile(r" {0,3}##[ \t]+Unresolved Settings(?:[ \t]+#+)?[ \t]*")
_POSSIBLE_TARGET_HEADING = re.compile(r" {0,3}##[ \t]+.*Unresolved Settings")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_AMBIGUOUS_ORDERED_BOUNDARY = (
    "The checklist contains an ambiguous ordered list boundary."
    " Put a blank line before the numbered list."
)
_AMBIGUOUS_SECTION = (
    "Markdown structure makes the unresolved checklist item ambiguous."
    " Separate the surrounding Markdown blocks with blank lines."
)
_NEW_FOLLOW_UP_STATE = "  - Owner follow-up state: `not yet asked`."
_FOLLOW_UP_STATE_PREFIX = "  - Owner follow-up state:"
_FOLLOW_UP_STATES = (
    _NEW_FOLLOW_UP_STATE,
    "  - Owner follow-up state: `asked and deferred`.",
    "  - Owner follow-up state: `unavailable through current safe tooling / manual review required`.",
)
_DEPRECATION_LINE = re.compile(
    r"  - (?:Local lockfile inspected|Operator-recorded lock inspection date)"
    r" (?P<observed>[0-9]{4}-[0-9]{2}-[0-9]{2}) \(UTC\)\."
    r" This install location has a deprecation declaration\."
)
WriterStatus = Literal[
    "not_authorized", "already_present", "stale", "unknown", "returned", "raised"
]
OwnerDecision = Literal["approved", "declined", "deferred"]
ReadbackEffect = Literal["unknown", "unchanged", "different", "complete", "preexisting"]


class ChecklistStructureError(TemplateSyncMaterializationError):
    """Report a fixed checklist structure diagnostic without file content."""


@dataclass(frozen=True)
class ChecklistChangeScope:
    """Identify the exact item, destination, intended change, and mechanism."""

    item_sha256: str
    repository_root: str
    destination: str
    baseline_sha256: str
    expected_sha256: str
    mechanism: str
    lock_inspected_on: str


@dataclass(frozen=True)
class ChecklistChange:
    """Keep the approved byte-level insertion and complete target baseline together."""

    scope: ChecklistChangeScope
    baseline: bytes
    expected: bytes


@dataclass(frozen=True)
class ChecklistWriteAttempt:
    """Keep the actual writer outcome and its approved scope for one attempt."""

    attempt_id: str
    scope: ChecklistChangeScope
    observed_at: str
    writer_status: WriterStatus
    writer_return: str | None = None
    writer_error: str | None = None


@dataclass(frozen=True)
class ChecklistDifference:
    """Identify a byte discrepancy without retaining maintainer-owned prose."""

    first_different_byte: int
    expected_size: int
    observed_size: int
    line_endings_only: bool


@dataclass(frozen=True)
class ChecklistReadback:
    """Record a fresh observation of the exact target separately from the writer."""

    attempt_id: str
    observed_at: str
    effect: ReadbackEffect
    observed_sha256: str | None = None
    read_error: str | None = None
    difference: ChecklistDifference | None = None


@dataclass(frozen=True)
class ChecklistOwnerDecision:
    """Keep the operator-supplied record of an owner decision about one change."""

    decision: OwnerDecision
    owner: str
    decided_on: str
    reference: str
    scope: ChecklistChangeScope


def _decode_scope(raw: object, repo_root: Path) -> ChecklistChangeScope:
    """Decode the exact plan identity and bind it to the current checkout."""

    if (
        not isinstance(raw, dict)
        or raw.keys() != {field.name for field in fields(ChecklistChangeScope)}
        or any(not isinstance(value, str) for value in raw.values())
    ):
        raise TemplateSyncMaterializationError("The record requires every checklist scope field.")
    scope = ChecklistChangeScope(**cast(dict[str, str], raw))
    if (
        scope.repository_root != str(repo_root.resolve())
        or scope.destination != DEFAULT_ADOPTION_TODO_PATH
        or scope.mechanism != CHECKLIST_CHANGE_MECHANISM
        or parse_checklist_date(scope.lock_inspected_on) is None
        or any(
            _SHA256.fullmatch(value) is None
            for value in (scope.item_sha256, scope.baseline_sha256, scope.expected_sha256)
        )
    ):
        raise TemplateSyncMaterializationError("The record does not identify this checklist scope.")
    return scope


def parse_checklist_date(value: object) -> date | None:
    """Parse an exact calendar date from a stored record or CLI input."""

    if isinstance(value, str):
        try:
            parsed = date.fromisoformat(value)
            if parsed.isoformat() == value:
                return parsed
        except ValueError:
            pass
    return None


def decode_checklist_decision(
    raw: object, repo_root: Path, *, today: date
) -> ChecklistOwnerDecision:
    """Decode an explicitly supplied caller record of the actual owner's decision."""

    if not isinstance(raw, dict) or raw.keys() != {
        "decision",
        "owner",
        "decided_on",
        "reference",
        "scope",
    }:
        raise TemplateSyncMaterializationError("Expected a complete checklist owner decision.")
    decision = raw["decision"]
    owner = raw["owner"]
    decided_on = raw["decided_on"]
    reference = raw["reference"]
    if (
        decision not in ("approved", "declined", "deferred")
        or not isinstance(owner, str)
        or not owner.strip()
        or not isinstance(reference, str)
        or not reference.strip()
        or not isinstance(decided_on, str)
    ):
        raise TemplateSyncMaterializationError("The checklist decision requires attribution.")
    decision_date = parse_checklist_date(decided_on)
    scope = _decode_scope(raw["scope"], repo_root)
    if (
        decision_date is None
        or decision_date > today
        or scope.lock_inspected_on > today.isoformat()
    ):
        raise TemplateSyncMaterializationError(
            "The checklist decision and lock inspection require ISO dates no later than today."
        )
    return ChecklistOwnerDecision(
        cast(OwnerDecision, decision),
        owner,
        decided_on,
        reference,
        scope,
    )


def decode_checklist_attempt(raw: object, repo_root: Path) -> ChecklistWriteAttempt:
    """Validate the stored result of a prior attempt for read-only reconciliation."""

    if not isinstance(raw, dict) or raw.keys() != {
        field.name for field in fields(ChecklistWriteAttempt)
    }:
        raise TemplateSyncMaterializationError("Expected a complete checklist attempt receipt.")
    attempt_id = raw["attempt_id"]
    observed_at = raw["observed_at"]
    writer_status = raw["writer_status"]
    writer_return = raw["writer_return"]
    writer_error = raw["writer_error"]
    if (
        not isinstance(attempt_id, str)
        or not _is_attempt_id(attempt_id)
        or not _is_observed_at(observed_at)
        or writer_status
        not in ("not_authorized", "already_present", "stale", "unknown", "returned", "raised")
        or (writer_return is not None and not isinstance(writer_return, str))
        or (writer_error is not None and not isinstance(writer_error, str))
    ):
        raise TemplateSyncMaterializationError("The checklist attempt receipt is invalid.")
    scope = _decode_scope(raw["scope"], repo_root)
    if (
        (writer_status == "returned") != (writer_return is not None)
        or (writer_status == "raised" and writer_error is None)
        or (writer_error is not None and writer_status not in ("raised", "stale"))
        or (writer_status == "already_present" and scope.baseline_sha256 != scope.expected_sha256)
    ):
        raise TemplateSyncMaterializationError("The saved writer status and result disagree.")
    return ChecklistWriteAttempt(
        attempt_id,
        scope,
        cast(str, observed_at),
        cast(WriterStatus, writer_status),
        writer_return,
        writer_error,
    )


def _is_attempt_id(value: str) -> bool:
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False


def _is_observed_at(value: object) -> bool:
    if isinstance(value, str):
        try:
            observed = datetime.fromisoformat(value)
            return (
                observed.tzinfo is UTC
                and observed.isoformat() == value
                and observed <= datetime.now(UTC)
            )
        except ValueError:
            pass
    return False


def validate_checklist_readback(raw: object, attempt: ChecklistWriteAttempt) -> None:
    """Reject a saved observation that disagrees with the exact attempt."""

    expected_fields = {field.name for field in fields(ChecklistReadback)}
    if not isinstance(raw, dict) or raw.keys() not in (
        expected_fields,
        expected_fields - {"difference"},
    ):
        raise TemplateSyncMaterializationError("Expected a complete checklist observation.")
    digest = raw["observed_sha256"]
    effect = raw["effect"]
    error = raw["read_error"]
    difference = raw.get("difference")
    if (
        raw["attempt_id"] != attempt.attempt_id
        or not _is_observed_at(raw["observed_at"])
        or (error is not None and not isinstance(error, str))
        or (
            digest is not None
            and (not isinstance(digest, str) or _SHA256.fullmatch(digest) is None)
        )
        or effect != _observed_effect(attempt, digest)
        or (effect != "unknown" and error is not None)
        or (attempt.writer_status == "not_authorized" and digest is not None)
        or (difference is not None and (effect != "different" or not _valid_difference(difference)))
    ):
        raise TemplateSyncMaterializationError("Checklist observation and attempt disagree.")


def _valid_difference(raw: object) -> bool:
    """Validate the shape of a saved byte discrepancy without its source bytes."""

    if not isinstance(raw, dict) or raw.keys() != {
        field.name for field in fields(ChecklistDifference)
    }:
        return False
    start, expected, observed = (
        raw[key] for key in ("first_different_byte", "expected_size", "observed_size")
    )
    return (
        type(start) is int
        and type(expected) is int
        and type(observed) is int
        and 0 <= start <= min(expected, observed)
        and start < max(expected, observed)
        and isinstance(raw["line_endings_only"], bool)
    )


def _starts_list_boundary(line: str) -> bool:
    """Identify possible block boundaries."""

    return bool(
        _ATX_HEADING.match(line)
        or _SETEXT_UNDERLINE.fullmatch(line)
        or _THEMATIC_BREAK.fullmatch(line)
        or _REFERENCE_DEFINITION.match(line)
        or LIST_MARKER_RE.match(line)
        or _BARE_LIST_MARKER.fullmatch(line)
        or _RAW_HTML_BLOCK_START.match(line)
        or line.lstrip(" ").startswith((">", "<!--"))
        or parse_fence_open_from_content(line, allow_arbitrary_indent=False)
    )


def _may_continue_list_paragraph(line: str) -> bool:
    """Identify lines that can lazily continue an open list paragraph."""

    return bool(
        _REFERENCE_DEFINITION.match(line)
        or _SETEXT_LIKE_CONTINUATION.fullmatch(line)
        or not _starts_list_boundary(line)
    )


_ParagraphOwner = tuple[tuple[Literal["list", "quote"], int], ...]
_ReferenceGrammar = Literal["all", "gfm", "micromark"]


def _padded_ordered_one(marker: str) -> bool:
    number = marker[:-1]
    return number.startswith("0") and number.lstrip("0") == "1"


def _list_interrupts_paragraph(item: re.Match[str], *, allow_padded_ordered: bool) -> bool:
    marker = item["marker"]
    return bool(item["rest"].strip(" ")) and (
        len(marker) == 1
        or marker[:-1] == "1"
        or (allow_padded_ordered and _padded_ordered_one(marker))
    )


def _item_leaf_content(
    line: str, *, continuing_paragraph: bool = False, allow_padded_ordered: bool = False
) -> tuple[str, _ParagraphOwner]:
    """Find the block text and the explicit containers introducing it."""

    owner: list[tuple[Literal["list", "quote"], int]] = []
    while line:
        depth, end = consume_blockquote_prefix(line, allow_arbitrary_indent=False)
        if depth:
            owner.append(("quote", depth))
            line = line[end:]
        elif marker := LIST_MARKER_RE.match(line):
            if continuing_paragraph and not _list_interrupts_paragraph(
                marker, allow_padded_ordered=allow_padded_ordered
            ):
                break
            owner.append(("list", marker.start("rest")))
            line = marker["rest"]
        else:
            break
        continuing_paragraph = False
    return line, tuple(owner)


def _match_container_prefix(
    line: str, owner: _ParagraphOwner, *, allow_new_list_items: bool = False
) -> tuple[str, _ParagraphOwner]:
    """Return content and the deepest matching container prefix."""

    matched: list[tuple[Literal["list", "quote"], int]] = []
    for kind, width in owner:
        if kind == "list":
            if line.strip(" \t") and not line.startswith(" " * width):
                marker = LIST_MARKER_RE.match(line) if allow_new_list_items else None
                if marker is None or marker.start("rest") != width:
                    break
            matched.append(("list", width))
            line = line[width:]
        else:
            consumed = 0
            for _ in range(width):
                quote = re.match(r" {0,3}> ?", line)
                if quote is None:
                    break
                consumed += 1
                line = line[quote.end() :]
            if consumed:
                matched.append(("quote", consumed))
            if consumed < width:
                break
    return line, tuple(matched)


def _table_cells(line: str) -> list[str]:
    """Count only unescaped separators and omit optional outer pipes."""

    cells = _TABLE_CELL_SEPARATOR.split(line.strip())
    first = int(not cells[0])
    last = len(cells) - int(not cells[-1])
    return cells[first:last]


def _table_alignment_width(line: str) -> int:
    if line.startswith("    ") or len(line.lstrip()) < 2 or line.lstrip().startswith("- "):
        return 0
    cells = _table_cells(line)
    return len(cells) if all(_TABLE_ALIGNMENT_CELL.fullmatch(cell.strip()) for cell in cells) else 0


def _continues_table_row(line: str, *, gfm_blocks: bool) -> bool:
    """Recognize body rows using the active table grammar's whitespace."""

    if not line.strip(" \t" if gfm_blocks else _JAVASCRIPT_WHITESPACE) or line.startswith("    "):
        return False
    if _REFERENCE_DEFINITION.match(line):
        return True
    if _SETEXT_UNDERLINE.fullmatch(line):
        return not (_THEMATIC_BREAK.fullmatch(line) or _BARE_LIST_MARKER.fullmatch(line))
    return not _starts_list_boundary(line)


def _complete_reference_custom_tag(tail: str, *, closing: bool) -> bool:
    """Recognize a complete Markdown-it tag with fixed work per source character."""

    if closing:
        return tail.strip(_JAVASCRIPT_WHITESPACE) == ">"
    states = {"between"}
    for char in tail:
        classes = {char}
        if char in _JAVASCRIPT_WHITESPACE:
            classes.add("space")
        if (char.isascii() and char.isalpha()) or char in "_:":
            classes.add("name_start")
        if "name_start" in classes or (char.isascii() and char.isdigit()) or char in ".-":
            classes.add("name_continue")
        if ord(char) > 32 and char not in "\"'=<>\x60":
            classes.add("bare")
        if char != "'":
            classes.add("non_single")
        if char != '"':
            classes.add("non_double")
        states = {
            next_state
            for state in states
            for char_class, next_state in _HTML_TAG_TRANSITIONS[state]
            if char_class in classes
        }
        if not states:
            return False
    return "ended" in states


def _html_tag_terminates(
    suffix: str, *, markdown_it_blocks: bool, gfm_blocks: bool, allow_self_closing: bool
) -> bool:
    space = _JAVASCRIPT_WHITESPACE if markdown_it_blocks else (" \t\v\f" if gfm_blocks else " \t")
    return (
        not suffix or suffix[0] in space + ">" or (allow_self_closing and suffix.startswith("/>"))
    )


def _reference_html_tag(content: str, *, markdown_it_blocks: bool, gfm_blocks: bool) -> bool:
    """Identify an HTML block tag in the active renderer's vocabulary."""

    tag = _REFERENCE_HTML_TAG.match(content)
    if tag is None:
        return False
    name = tag[1].lower()
    if name == ("search" if gfm_blocks else "source"):
        return False
    return _html_tag_terminates(
        content[tag.end() :],
        markdown_it_blocks=markdown_it_blocks,
        gfm_blocks=gfm_blocks,
        allow_self_closing=True,
    )


def _reference_raw_tag(content: str, *, markdown_it_blocks: bool, gfm_blocks: bool) -> bool:
    tag = _REFERENCE_RAW_TAG.match(content)
    return tag is not None and _html_tag_terminates(
        content[tag.end() :],
        markdown_it_blocks=markdown_it_blocks,
        gfm_blocks=gfm_blocks,
        allow_self_closing=False,
    )


def _interrupts_reference(content: str, *, markdown_it_blocks: bool, gfm_blocks: bool) -> bool:
    """Apply the active grammar's paragraph interruption rules to a continuation."""

    if content.startswith("    "):
        return False
    marker = LIST_MARKER_RE.match(content)
    return bool(
        _ATX_HEADING.match(content)
        or _THEMATIC_BREAK.fullmatch(content)
        or _REFERENCE_TITLE_BLOCK_OPENER.match(content)
        or _reference_raw_tag(content, markdown_it_blocks=markdown_it_blocks, gfm_blocks=gfm_blocks)
        or _reference_html_tag(
            content, markdown_it_blocks=markdown_it_blocks, gfm_blocks=gfm_blocks
        )
        or (not gfm_blocks and _REFERENCE_LOWER_DECLARATION.match(content))
        or parse_fence_open_from_content(content, allow_arbitrary_indent=False)
        or (not markdown_it_blocks and _SETEXT_UNDERLINE.fullmatch(content))
        or (markdown_it_blocks and _BARE_LIST_MARKER.fullmatch(content))
        or (
            marker
            and (
                markdown_it_blocks or _list_interrupts_paragraph(marker, allow_padded_ordered=False)
            )
        )
    )


def _reference_continuation_ends(
    physical: tuple[str, ...],
    index: int,
    raw: str,
    owner: _ParagraphOwner,
    html_spans: dict[int, int],
    *,
    markdown_it_blocks: bool,
    gfm_blocks: bool,
) -> bool:
    if not _interrupts_reference(raw, markdown_it_blocks=markdown_it_blocks, gfm_blocks=gfm_blocks):
        return False
    end = _reference_html_span(
        physical, index, raw, owner, markdown_it_blocks=markdown_it_blocks, gfm_blocks=gfm_blocks
    )
    if end is not None:
        html_spans[index] = end
    return True


def _reference_definition(
    physical: tuple[str, ...],
    index: int,
    line: str,
    owner: _ParagraphOwner,
    html_spans: dict[int, int],
    *,
    markdown_it_blocks: bool,
    gfm_blocks: bool,
) -> tuple[int, re.Match[str]] | None:
    """Locate a reference label's closing line without absorbing other blocks."""

    if definition := _REFERENCE_DEFINITION.match(line):
        return index, definition
    if not _OPEN_REFERENCE_LABEL.fullmatch(line):
        return None
    parts = [line]
    for current in range(index + 1, len(physical)):
        raw, matched = _match_container_prefix(physical[current].expandtabs(4), owner)
        content = raw.strip(" \t")
        if not content or _reference_continuation_ends(
            physical,
            current,
            raw,
            matched,
            html_spans,
            markdown_it_blocks=markdown_it_blocks,
            gfm_blocks=gfm_blocks,
        ):
            break
        parts.append(content)
        if _REFERENCE_LABEL_END.match(content):
            definition = _REFERENCE_DEFINITION.match("\n".join(parts))
            return (current, definition) if definition is not None else None
        if not _REFERENCE_LABEL_CONTINUATION.fullmatch(content):
            break
    return None


def _reference_html_span(
    physical: tuple[str, ...],
    index: int,
    content: str,
    owner: _ParagraphOwner,
    *,
    markdown_it_blocks: bool,
    gfm_blocks: bool,
) -> int | None:
    """Track a paragraph-interrupting HTML block inside reference title lookahead."""

    declaration = not gfm_blocks and _REFERENCE_LOWER_DECLARATION.match(content) is not None
    if not declaration and not _reference_html_tag(
        content, markdown_it_blocks=markdown_it_blocks, gfm_blocks=gfm_blocks
    ):
        return None
    end = index
    while end + 1 < len(physical) and (not declaration or ">" not in content):
        following, matched = _match_container_prefix(physical[end + 1].expandtabs(4), owner)
        if matched != owner or (not declaration and not following.strip(" \t")):
            break
        end += 1
        content = following
    return end


def _reference_title_end(
    physical: tuple[str, ...],
    index: int,
    title: str,
    owner: _ParagraphOwner,
    *,
    markdown_it_blocks: bool,
    gfm_blocks: bool,
    html_spans: dict[int, int],
) -> int | None:
    """Find a complete optional reference title, including nonblank continuations."""

    closer = _REFERENCE_TITLE_CLOSERS.get(title[:1])
    if closer is None:
        return None
    for current in range(index, len(physical)):
        content = title[1:]
        if current > index:
            raw, matched = _match_container_prefix(physical[current].expandtabs(4), owner)
            content = raw.strip(" \t")
            if not content:
                return None
            if _reference_continuation_ends(
                physical,
                current,
                raw,
                matched,
                html_spans,
                markdown_it_blocks=markdown_it_blocks,
                gfm_blocks=gfm_blocks,
            ):
                return None
        closing = closer.match(content)
        if closing is not None:
            return current if not content[closing.end() :].strip(" \t") else None
    return None


def _reference_label_line_length(line: str, start: int, end: int, *, gfm_blocks: bool) -> int:
    """Measure a label span whose offsets come from the expanded physical line."""

    if "\t" not in line:
        text = line[start:end]
        return len(text.encode("utf-8" if gfm_blocks else "utf-16-le")) // (1 if gfm_blocks else 2)

    expanded_column = physical_column = length = 0
    for char in line:
        expanded_width = 4 - expanded_column % 4 if char == "\t" else 1
        units = 4 - physical_column % 4 if char == "\t" else 1 + (ord(char) > 0xFFFF)
        overlap = min(end, expanded_column + expanded_width) - max(start, expanded_column)
        if overlap > 0:
            if overlap != expanded_width:
                # A container prefix can consume part of a tab, leaving spaces.
                length += overlap
            elif gfm_blocks:
                length += len(char.encode("utf-8"))
            else:
                length += units
        physical_column += units
        expanded_column += expanded_width
        if expanded_column >= end:
            break
    return length


def _reference_label_has_room(
    physical: tuple[str, ...],
    first: int,
    last: int,
    first_line: str,
    definition: re.Match[str],
    owner: _ParagraphOwner,
    *,
    gfm_blocks: bool,
) -> bool:
    """Check the parser's limit using physical source rather than normalized text."""

    label_start = definition.start("label")
    final_line = definition.string.rsplit("\n", 1)[-1]
    label_end = definition.end("label") - (len(definition.string) - len(final_line))
    # cmark-gfm counts UTF-8 bytes including line feeds. Micromark counts
    # UTF-16 units and expanded tabs, without line feeds.
    length = last - first if gfm_blocks else 0
    limit = 1000 if gfm_blocks else 999
    for index in range(first, last + 1):
        line = physical[index]
        expanded = line.expandtabs(4)
        if index == first:
            prefix = len(expanded) - len(first_line)
            start = prefix + label_start
        else:
            content, _ = _match_container_prefix(expanded, owner)
            prefix = len(expanded) - len(content.lstrip(" "))
            start = prefix if gfm_blocks else len(expanded) - len(content)
        end = prefix + label_end if index == last else len(expanded)
        length += _reference_label_line_length(line, start, end, gfm_blocks=gfm_blocks)
        if length > limit:
            return False
    return True


def _reference_block(
    physical: tuple[str, ...],
    index: int,
    line: str,
    owner: _ParagraphOwner,
    html_spans: dict[int, int],
    *,
    markdown_it_blocks: bool = False,
    gfm_blocks: bool = False,
) -> tuple[int, _ReferenceGrammar] | None:
    """Find a reference's end and the destination grammar that admits it."""

    parsed = _reference_definition(
        physical,
        index,
        line,
        owner,
        html_spans,
        markdown_it_blocks=markdown_it_blocks,
        gfm_blocks=gfm_blocks,
    )
    if parsed is None:
        return None
    label_end, definition = parsed
    label = definition["label"]
    if not label.strip(_JAVASCRIPT_WHITESPACE if markdown_it_blocks else " \t\n"):
        return None
    if not markdown_it_blocks and not _reference_label_has_room(
        physical, index, label_end, line, definition, owner, gfm_blocks=gfm_blocks
    ):
        return None
    index = label_end
    rest = definition.string[definition.end() :].strip(" \t")
    if not rest:
        index += 1
        if index == len(physical):
            return None
        raw, matched = _match_container_prefix(physical[index].expandtabs(4), owner)
        rest = raw.strip(" \t")
        setext_like = _SETEXT_LIKE_CONTINUATION.fullmatch(rest) is not None
        indented = raw.startswith("    ")
        if (
            indented
            and markdown_it_blocks
            and any(kind == "list" for kind, _ in owner[len(matched) :])
        ):
            # The missing list margin can leave a block terminator active.
            indented = setext_like or rest == "-"
        # An explicitly owned underline competes with a destination in CommonMark.
        literal_destination = indented or (setext_like and (markdown_it_blocks or matched != owner))
        if not literal_destination and _reference_continuation_ends(
            physical,
            index,
            raw,
            matched,
            html_spans,
            markdown_it_blocks=markdown_it_blocks,
            gfm_blocks=gfm_blocks,
        ):
            return None
        if not literal_destination and _starts_list_boundary(rest) and not rest.startswith("<"):
            return None
    destination = (_GFM_REFERENCE_DESTINATION if gfm_blocks else _REFERENCE_DESTINATION).match(rest)
    if destination is None:
        return None
    depth = 0
    deepest = 0
    if not destination[0].startswith("<"):
        for mark in _REFERENCE_PARENTHESIS.findall(destination[0]):
            if mark == "(":
                depth += 1
                deepest = max(deepest, depth)
            elif mark == ")":
                depth -= 1
                if depth < 0:
                    return None
    # cmark-gfm and Markdown-it cap unescaped destination nesting at 32.
    if depth and deepest > 32:
        return None
    grammar: _ReferenceGrammar = "all"
    if depth:
        grammar = "gfm"
    elif deepest > 32:
        grammar = "micromark"
    trailing = rest[destination.end() :]
    if trailing:
        if trailing[0] not in " \t":
            return None
        after = _reference_title_end(
            physical,
            index,
            trailing.lstrip(" \t"),
            owner,
            markdown_it_blocks=markdown_it_blocks,
            gfm_blocks=gfm_blocks,
            html_spans=html_spans,
        )
        return (after, grammar) if after is not None else None
    if index + 1 < len(physical):
        raw, _ = _match_container_prefix(physical[index + 1].expandtabs(4), owner)
        title = raw.strip(" \t")
        after = _reference_title_end(
            physical,
            index + 1,
            title,
            owner,
            markdown_it_blocks=markdown_it_blocks,
            gfm_blocks=gfm_blocks,
            html_spans=html_spans,
        )
        if after is not None:
            return after, grammar
    return index, grammar


def _uncertain_ordered_block_end(
    content: str, physical: tuple[str, ...], index: int, item_indent: int
) -> int | None:
    """Keep harmless literal blocks and refuse an ambiguous structural boundary."""

    fence = parse_fence_open_from_content(content, allow_arbitrary_indent=False)
    comment = content.lstrip(" ").startswith("<!--")
    if not fence and not comment:
        if (
            content.startswith("    ")
            or _RAW_HTML_BLOCK_START.match(content)
            or _ATX_HEADING.match(content)
            or _THEMATIC_BREAK.fullmatch(content)
            or "<!--" in content
            or _SETEXT_UNDERLINE.fullmatch(content)
        ):
            raise ChecklistStructureError(_AMBIGUOUS_ORDERED_BOUNDARY)
        return None

    physical_open = physical[index].expandtabs(4)
    if comment:
        common_opener = re.match(r" {0,3}<!--", physical_open) is not None
    else:
        common_opener = (
            parse_fence_open_from_content(physical_open, allow_arbitrary_indent=False) == fence
        )
    if not common_opener:
        raise ChecklistStructureError(_AMBIGUOUS_ORDERED_BOUNDARY)

    for end in range(index, len(physical)):
        candidate = content if end == index else physical[end].expandtabs(4)
        if end > index and candidate.strip() and not candidate.startswith(" " * item_indent):
            break
        if comment:
            before, close, after = candidate.partition("-->")
            if (
                close
                and not after.strip()
                and (end == index or not _starts_list_boundary(before.lstrip(" ")))
            ):
                return end
        elif fence is not None and end > index:
            indentation = len(candidate) - len(candidate.lstrip(" "))
            if item_indent <= indentation <= 3 and parse_fence_close_from_content(
                candidate,
                fence_character=fence[0],
                minimum_length=fence[1],
                allow_arbitrary_indent=False,
            ):
                return end
        if end > index and _starts_list_boundary(candidate.lstrip(" ")):
            break

    raise ChecklistStructureError(_AMBIGUOUS_ORDERED_BOUNDARY)


_TableHeader = tuple[_ParagraphOwner, int, bool]


def _parent_container_table_header(
    line: str, next_line: str, owner: _ParagraphOwner
) -> _TableHeader | None:
    """Find a Markdown-it table header that takes precedence over opening a container."""

    for depth, (kind, width) in enumerate(owner):
        for kept in range(width if kind == "quote" else 1):
            parent = owner[:depth] + ((("quote", kept),) if kept else ())
            header, header_owner = _match_container_prefix(line, parent, allow_new_list_items=True)
            delimiter, delimiter_owner = _match_container_prefix(next_line, parent)
            if (
                header_owner != parent
                or delimiter_owner != parent
                or not (LIST_MARKER_RE.match(header) or re.match(r" {0,3}>", header))
                or "|" not in header
                or delimiter.startswith("    ")
            ):
                continue
            columns = len(_table_cells(header))
            if columns and _table_alignment_width(delimiter) == columns:
                return parent, columns, True
    return None


def _visible_lines(
    text: str, *, markdown_it_blocks: bool = False, tables: bool = False, gfm_blocks: bool = False
) -> tuple[tuple[str | None, ...], set[int], set[int], bool]:
    """Keep physical lines while treating fences and HTML comments as opaque."""

    lines: list[str | None] = []
    targets: set[int] = set()
    document_sections: set[int] = set()
    document_paragraph: int | None = None
    latest_section = -1
    compare_block_views = False
    allow_padded_ordered = markdown_it_blocks or gfm_blocks
    fence: MarkdownFence | None = None
    in_comment = False
    comment_in_list = False
    comment_quote_depth = 0
    in_indented_code = False
    can_start_indented_code = True
    list_indent = 0
    bare_list_indent = 0
    paragraph_context: Literal["closed", "document", "container", "uncertain"] = "closed"
    open_container: _ParagraphOwner = ()
    after_reference = False
    after_lazy_reference = False
    uncertain_ordered_indent = 0
    opaque_until = -1
    reference_html_spans: dict[int, int] = {}
    # Owner, column count, and whether Markdown-it can recognize the header.
    possible_table_header: _TableHeader | None = None
    reference_header: tuple[int, _ParagraphOwner, _TableHeader] | None = None
    active_table: _ParagraphOwner | None = None
    parent_table_header: _TableHeader | None = None
    physical = tuple(line_body(raw) for raw in markdown_lines(text))
    first_target = len(physical)
    last_possible_target = max(
        (index for index, line in enumerate(physical) if _POSSIBLE_TARGET_HEADING.match(line)),
        default=-1,
    )
    for index, line in enumerate(physical):
        if latest_section > first_target and index > last_possible_target:
            # The remaining blocks cannot change the target or any item in its section.
            lines.extend([None] * (len(physical) - index))
            break
        previous_document_paragraph, document_paragraph = document_paragraph, None
        previous_table_header, possible_table_header = possible_table_header, None
        previous_table, active_table = active_table, None
        if index <= opaque_until:
            lines.append(None)
            continue
        expanded = line.expandtabs(4)
        prior_paragraph = paragraph_context
        previous_reference, after_reference = after_reference, False
        previous_lazy_reference, after_lazy_reference = after_lazy_reference, False
        if parent_table_header is not None and markdown_it_blocks and tables:
            open_container = parent_table_header[0]
            previous_table_header = parent_table_header
            list_indent = (
                open_container[0][1] if open_container and open_container[0][0] == "list" else 0
            )
        parent_table_header = None
        container_line, matched_container = _match_container_prefix(expanded, open_container)
        if reference_header is not None and index == reference_header[0] + 1:
            if matched_container == reference_header[1]:
                previous_table_header = reference_header[2]
            reference_header = None
        same_owner = matched_container == open_container
        same_leaf = (
            bool(open_container)
            and same_owner
            and prior_paragraph in ("container", "uncertain")
            and not (previous_reference and markdown_it_blocks)
        )
        # Definition-only paragraphs and list markers can share a physical owner
        # while different Markdown grammars disagree about the paragraph.
        reference_marker = LIST_MARKER_RE.match(container_line) if previous_reference else None
        reference_then_noninterrupting_list = (
            previous_reference
            and same_owner
            and (
                _BARE_LIST_MARKER.fullmatch(container_line) is not None
                or (
                    reference_marker is not None
                    and not _list_interrupts_paragraph(
                        reference_marker, allow_padded_ordered=allow_padded_ordered
                    )
                )
            )
        )
        compare_block_views |= reference_then_noninterrupting_list
        reference_then_dash = (
            previous_reference
            and same_owner
            and _THEMATIC_BREAK.fullmatch(container_line) is not None
            and _SETEXT_UNDERLINE.fullmatch(container_line) is not None
        )
        compare_block_views |= reference_then_dash
        gfm_reference_dash = reference_then_dash and gfm_blocks
        # A definition can leave a following lazy line in different blocks across renderers.
        reference_laziness = (
            previous_reference
            and matched_container != open_container
            and bool(container_line.strip())
            and _may_continue_list_paragraph(container_line)
        )
        compare_block_views = compare_block_views or reference_laziness
        lazy_continuation = (
            paragraph_context in ("container", "uncertain")
            and fence is None
            and not in_comment
            and _may_continue_list_paragraph(expanded)
        )
        if uncertain_ordered_indent and expanded.strip():
            if line_is_outside_list_item(expanded, uncertain_ordered_indent):
                if not lazy_continuation:
                    uncertain_ordered_indent = 0
            else:
                end = _uncertain_ordered_block_end(
                    expanded[uncertain_ordered_indent:], physical, index, uncertain_ordered_indent
                )
                if end is not None:
                    opaque_until = end
                    paragraph_context = "uncertain"
                    lines.append(None)
                    continue
        if fence is not None:
            content = active_fence_content(expanded, fence)
            if content is not None:
                lines.append(None)
                if parse_fence_close_from_content(
                    content,
                    fence_character=fence.character,
                    minimum_length=fence.length,
                    allow_arbitrary_indent=fence.allow_arbitrary_indent,
                ):
                    fence = None
                    can_start_indented_code = True
                continue
            fence = None
            paragraph_context = "closed"
        if (
            bare_list_indent
            and expanded.startswith(" " * bare_list_indent)
            and expanded[bare_list_indent:].strip(" ")
        ):
            raise ChecklistStructureError(
                "The checklist contains indented content immediately after an empty list marker."
                " Put the first item text on the marker line or separate the following block."
            )
        bare_list_indent = 0
        if (
            list_indent
            and not lazy_continuation
            and line_is_outside_list_item(expanded, list_indent)
        ):
            list_indent = 0
            if comment_in_list:
                in_comment = False
                comment_in_list = False
        if in_comment and comment_quote_depth:
            quote_depth, _ = consume_blockquote_prefix(expanded, allow_arbitrary_indent=False)
            if quote_depth < comment_quote_depth:
                in_comment = False
                comment_in_list = False
        list_marker = LIST_MARKER_RE.match(expanded)
        list_label = list_marker["marker"] if list_marker is not None else ""
        bare_marker = False
        opened_in_comment = in_comment
        if not in_comment:
            content = (
                expanded[list_indent:]
                if list_indent and not line_is_outside_list_item(expanded, list_indent)
                else expanded
            )
            reference_line, reference_prefixes = _item_leaf_content(
                container_line,
                continuing_paragraph=same_leaf or paragraph_context == "document",
                allow_padded_ordered=allow_padded_ordered,
            )
            reference_owner = matched_container + reference_prefixes
            if (
                previous_table is None
                and reference_line.lstrip(" ").startswith("[")
                and (paragraph_context == "closed" or previous_reference or reference_prefixes)
            ):
                commonmark_html: dict[int, int] = {}
                markdown_it_html: dict[int, int] = {}
                gfm_html: dict[int, int] = {}
                commonmark_reference = _reference_block(
                    physical, index, reference_line, reference_owner, commonmark_html
                )
                markdown_it_reference = _reference_block(
                    physical,
                    index,
                    reference_line,
                    reference_owner,
                    markdown_it_html,
                    markdown_it_blocks=True,
                )
                gfm_reference = _reference_block(
                    physical, index, reference_line, reference_owner, gfm_html, gfm_blocks=True
                )
                compare_block_views |= (
                    commonmark_reference != markdown_it_reference
                    or commonmark_reference != gfm_reference
                    or commonmark_html != markdown_it_html
                    or commonmark_html != gfm_html
                )
                reference = commonmark_reference
                html_spans = commonmark_html
                if markdown_it_blocks:
                    reference, html_spans = markdown_it_reference, markdown_it_html
                elif gfm_blocks:
                    reference, html_spans = gfm_reference, gfm_html
                reference_html_spans.update(html_spans)
                if reference is not None:
                    reference_end, grammar = reference
                    compare_block_views |= grammar != "all"
                    if (
                        grammar == "all"
                        or (grammar == "gfm" and gfm_blocks)
                        or (grammar == "micromark" and not allow_padded_ordered)
                    ):
                        # A table can claim a delimiter inside the definition's span.
                        for header_at in range(index, reference_end):
                            if header_at == index:
                                header, header_owner = reference_line, reference_owner
                            else:
                                header, header_owner = _match_container_prefix(
                                    physical[header_at].expandtabs(4), reference_owner
                                )
                            delimiter, delimiter_owner = _match_container_prefix(
                                physical[header_at + 1].expandtabs(4), reference_owner
                            )
                            if (
                                header_owner != reference_owner
                                or delimiter_owner != reference_owner
                            ):
                                continue
                            alignment = _table_alignment_width(delimiter)
                            has_pipe = "|" in header
                            columns = len(_table_cells(header)) if has_pipe else 1
                            if not alignment or columns != alignment:
                                continue
                            markdown_it_table = has_pipe and not header.startswith("    ")
                            gfm_table = _SETEXT_UNDERLINE.fullmatch(delimiter) is None
                            compare_block_views |= markdown_it_table or gfm_table
                            if tables and (gfm_table if gfm_blocks else markdown_it_table):
                                reference_end = header_at
                                break
                        opaque_until = reference_end
                        open_container = reference_owner
                        if reference_owner and reference_owner[0][0] == "list":
                            list_indent = reference_owner[0][1]
                        # The final physical row of a definition can instead be the
                        # header of a table that begins at the next owned delimiter.
                        end_line = physical[reference_end].expandtabs(4)
                        header = reference_line
                        if reference_end != index:
                            header, last_owner = _match_container_prefix(end_line, reference_owner)
                            after_lazy_reference = last_owner != reference_owner
                        indented_header = header.startswith("    ")
                        if not indented_header or not markdown_it_blocks:
                            has_pipe = "|" in header
                            columns = len(_table_cells(header)) if has_pipe else 1
                            reference_header = (
                                reference_end,
                                reference_owner,
                                (
                                    reference_owner,
                                    columns,
                                    has_pipe and not indented_header,
                                ),
                            )
                        paragraph_context = (
                            "closed" if reference_owner and markdown_it_blocks else "uncertain"
                        )
                        after_reference = True
                        can_start_indented_code = False
                        lines.append(None)
                        continue
            thematic_line = container_line if matched_container else expanded
            if not gfm_reference_dash and _THEMATIC_BREAK.fullmatch(thematic_line):
                alignment = _table_alignment_width(thematic_line)
                thematic_table = alignment > 0 and previous_table_header == (
                    matched_container,
                    alignment,
                    True,
                )
                compare_block_views = compare_block_views or thematic_table
                thematic_table = tables and not gfm_blocks and thematic_table
                if (
                    not list_indent
                    and not matched_container
                    and not thematic_table
                    and previous_document_paragraph is not None
                    and _SETEXT_UNDERLINE.fullmatch(expanded)
                ):
                    latest_section = previous_document_paragraph
                    document_sections.add(latest_section)
                if thematic_table:
                    active_table = matched_container
                open_container = matched_container
                paragraph_context = "closed"
                in_indented_code = False
                can_start_indented_code = True
                lines.append(line)
                continue
            indentation_line = container_line if matched_container else content
            reference_then_indented_prose = (
                previous_reference
                and indentation_line.startswith("    ")
                and bool(indentation_line.strip())
            )
            compare_block_views = compare_block_views or reference_then_indented_prose
            if (
                (in_indented_code and matched_container == open_container)
                or can_start_indented_code
                or (markdown_it_blocks and reference_then_indented_prose)
            ) and (
                indentation_line.startswith("    ")
                or (in_indented_code and not indentation_line.strip(" \t"))
            ):
                in_indented_code = True
                open_container = matched_container
                paragraph_context = "closed"
                lines.append(None)
                continue
            in_indented_code = False
            if list_indent and not line_is_outside_list_item(expanded, list_indent):
                relative_fence = parse_fence_open_from_content(
                    content, allow_arbitrary_indent=False
                )
                if relative_fence is not None:
                    fence = MarkdownFence(
                        *relative_fence,
                        quote_depth=0,
                        list_content_indent=list_indent,
                        allow_arbitrary_indent=False,
                    )
            # An ordered marker other than one cannot interrupt document prose.
            marker_can_interrupt = paragraph_context not in ("document", "uncertain") or (
                reference_then_noninterrupting_list and markdown_it_blocks
            )
            if list_marker is not None and not marker_can_interrupt:
                compare_block_views = compare_block_views or _padded_ordered_one(list_label)
            if list_marker is not None and not _list_interrupts_paragraph(
                list_marker, allow_padded_ordered=allow_padded_ordered
            ):
                if (
                    paragraph_context == "uncertain"
                    and not marker_can_interrupt
                    and list_marker["rest"].strip(" ")
                ):
                    uncertain_ordered_indent = (
                        list_marker.end("marker") + 1
                        if list_marker["rest"].startswith(" ")
                        else list_marker.start("rest")
                    )
                    _uncertain_ordered_block_end(
                        list_marker["rest"], physical, index, uncertain_ordered_indent
                    )
                if not marker_can_interrupt:
                    list_marker = None
            if (
                list_marker is not None
                and list_marker["rest"].startswith(" ")
                and list_marker["rest"].strip(" ")
            ):
                # Five or more spaces leave the first block as indented code.
                list_indent = list_indent or list_marker.end("marker") + 1
                in_indented_code = True
                paragraph_context = "closed"
                lines.append(None)
                continue
            leaf_marker = LIST_MARKER_RE.match(container_line) if same_leaf else None
            marker_continues_prose = leaf_marker is not None and not _list_interrupts_paragraph(
                leaf_marker, allow_padded_ordered=allow_padded_ordered
            )
            if (
                fence is None
                and not marker_continues_prose
                and (not list_label or list_marker is not None)
            ):
                fence = parse_markdown_fence_open(expanded, MARKDOWN_FENCE_CONTEXT)
            if fence is not None:
                if fence.list_content_indent is not None and not fence.quote_depth:
                    list_indent = list_indent or fence.list_content_indent
                open_container = matched_container
                paragraph_context = "closed"
                lines.append(None)
                continue
            if index in reference_html_spans:
                opaque_until = reference_html_spans.pop(index)
                open_container = matched_container
                paragraph_context = "closed"
                can_start_indented_code = True
                lines.append(None)
                continue
            js_space_tag = _RAW_HTML_JS_SPACE_TAG.match(expanded)
            raw_html = _RAW_HTML_BLOCK_START.match(expanded)
            tag_opener = expanded[js_space_tag.start("opener") :] if js_space_tag else ""
            interrupting_tag = tag_opener and (
                _reference_html_tag(tag_opener, markdown_it_blocks=True, gfm_blocks=False)
                or _reference_raw_tag(tag_opener, markdown_it_blocks=True, gfm_blocks=False)
            )
            # A lazy last row may have exited the physical reference owner already.
            # Keep the existing raw-HTML guard after explicitly owned definitions.
            reference_ended_outside_container = previous_reference and (
                not open_container or previous_lazy_reference
            )
            custom_tag_after_reference = (
                reference_ended_outside_container
                and not matched_container
                and js_space_tag is not None
                and expanded[: js_space_tag.start("opener")] in ("", " ", "  ", "   ")
                and not raw_html
                and not interrupting_tag
            )
            if (
                custom_tag_after_reference
                and js_space_tag is not None
                and _complete_reference_custom_tag(
                    expanded[js_space_tag.end() :], closing=tag_opener.startswith("</")
                )
            ):
                compare_block_views = True
                if markdown_it_blocks:
                    opaque_until = index
                    while opaque_until + 1 < len(physical) and physical[opaque_until + 1].strip(
                        " \t"
                    ):
                        opaque_until += 1
                    open_container = matched_container
                    paragraph_context = "closed"
                    can_start_indented_code = True
                    lines.append(None)
                    continue
            if raw_html or (
                js_space_tag
                and (
                    (paragraph_context == "closed" and not custom_tag_after_reference)
                    or reference_prefixes
                    or interrupting_tag
                )
            ):
                raise ChecklistStructureError(
                    "The checklist contains a raw HTML block. Put HTML examples in fenced code blocks."
                )
            reference_continues_document = (
                reference_then_noninterrupting_list
                and not open_container
                and not markdown_it_blocks
            )
            bare_marker = (
                not same_leaf
                and not reference_continues_document
                and _BARE_LIST_MARKER.fullmatch(expanded) is not None
            )
            if bare_marker:
                bare_list_indent = len(expanded.rstrip(" ")) + 1
            elif list_marker is not None and not list_indent:
                list_indent = list_marker.start("rest")

        marker_starts_leaf = list_marker is not None and list_marker.start("rest") == list_indent
        content_column = (
            list_indent
            if marker_starts_leaf or not line_is_outside_list_item(expanded, list_indent)
            else 0
        )
        raw_item_line = expanded[content_column:]
        visible = list(line)
        offset = 0
        inline_comment = False
        while offset < len(line):
            if in_comment:
                end = line.find("-->", offset)
                in_comment = end == -1
                # A block comment owns the physical line containing its closer.
                stop = len(line) if in_comment or not inline_comment else end + 3
                visible[offset:stop] = " " * (stop - offset)
                offset = stop
                continue
            marker = _INLINE_MARKER.search(line, offset)
            if marker is None:
                break
            offset = marker.end()
            escape_start = marker.start()
            while escape_start and line[escape_start - 1] == "\\":
                escape_start -= 1
            if (marker.start() - escape_start) % 2:
                continue
            if marker.group() == "<!--":
                in_comment = True
                comment_in_list = list_indent > 0
                prefix = "".join(visible[: marker.start()]).expandtabs(4)
                comment_quote_depth, quote_end = consume_blockquote_prefix(
                    prefix, allow_arbitrary_indent=False
                )
                prefix = prefix[quote_end:]
                if content_column and not comment_quote_depth:
                    prefix = prefix[content_column:]
                elif (not list_label or list_marker is not None) and (
                    item_marker := LIST_MARKER_RE.match(prefix)
                ):
                    prefix = item_marker["rest"]
                inline_comment = bool(prefix.strip()) or prefix.startswith("    ")
                offset = marker.start()
            else:
                delimiter = marker.group()
                closing_run = re.search(rf"(?<!`){delimiter}(?!`)", line[offset:])
                if closing_run is not None:
                    offset += closing_run.end()
        if (
            in_comment
            and inline_comment
            and prior_paragraph == "document"
            and not list_indent
            and re.match(r" {4,}<!--", expanded)
            and (index + 1 == len(physical) or not physical[index + 1].strip())
        ):
            # An unclosed inline comment cannot cross the paragraph boundary.
            in_comment = False
        if in_comment and inline_comment:
            raise ChecklistStructureError(
                "The checklist contains an ambiguous multiline inline comment."
                " Put multiline comments on their own lines."
            )
        body = "".join(visible)
        quote_depth, _ = consume_blockquote_prefix(expanded, allow_arbitrary_indent=False)
        in_container = bool(list_indent or quote_depth)
        masked_line = body.expandtabs(4)
        item_line = masked_line[content_column:]
        leaf, explicit_prefixes = _item_leaf_content(item_line) if in_container else (item_line, ())
        if same_leaf and not marker_starts_leaf:
            masked_container_line, _ = _match_container_prefix(masked_line, matched_container)
            leaf, _ = _item_leaf_content(
                masked_container_line,
                continuing_paragraph=True,
                allow_padded_ordered=allow_padded_ordered,
            )
        explicit_item_boundary = (
            same_leaf
            and not gfm_reference_dash
            and (
                (not previous_reference and _SETEXT_UNDERLINE.fullmatch(container_line) is not None)
                or _THEMATIC_BREAK.fullmatch(container_line) is not None
            )
        )
        owner = matched_container
        alignment = _table_alignment_width(leaf)
        piped_header = previous_table_header == (owner, alignment, True)
        plain_header = (
            previous_table_header == (owner, alignment, False)
            and _SETEXT_UNDERLINE.fullmatch(leaf) is None
        )
        begins_table = not marker_starts_leaf and alignment > 0 and (piped_header or plain_header)
        renders_table = tables and begins_table and (piped_header or gfm_blocks)
        if not in_container:
            if _NEIGHBORING_SECTION.match(body):
                latest_section = index
                document_sections.add(index)
                if _UNRESOLVED_ATX.fullmatch(body):
                    first_target = min(first_target, index)
                    targets.add(index)
            elif (
                previous_document_paragraph is not None
                and not renders_table
                and _SETEXT_UNDERLINE.fullmatch(body)
            ):
                latest_section = previous_document_paragraph
                document_sections.add(latest_section)
        continues_table = (
            previous_table == owner
            and not lazy_continuation
            and not marker_starts_leaf
            and _continues_table_row(leaf, gfm_blocks=gfm_blocks)
        )
        can_start_indented_code = (
            not leaf.strip(" \t")
            or _ATX_HEADING.match(leaf) is not None
            or explicit_item_boundary
            or (
                not lazy_continuation
                and not gfm_reference_dash
                and _THEMATIC_BREAK.fullmatch(leaf) is not None
            )
        )
        if (
            prior_paragraph in ("document", "container", "uncertain")
            and not opened_in_comment
            and not in_comment
            and re.match(r" {4,}<!--", raw_item_line)
        ):
            paragraph_context = prior_paragraph
            # Inside a container the completed comment can now belong to its own paragraph.
            after_reference = previous_reference and not open_container
            can_start_indented_code = False
            if after_reference:
                document_paragraph = index
        elif begins_table:
            compare_block_views = True
            if renders_table:
                active_table = owner
                paragraph_context = "closed"
                can_start_indented_code = True
            else:
                paragraph_context = "container" if in_container else "document"
        elif tables and continues_table:
            active_table = owner
            paragraph_context = "closed"
            can_start_indented_code = True
        elif (
            can_start_indented_code
            or (bare_marker and prior_paragraph != "document")
            or opened_in_comment
            or in_comment
            or re.match(r" {0,3}<!--", raw_item_line)
            or (
                not lazy_continuation
                and not marker_starts_leaf
                and not in_container
                and prior_paragraph == "document"
                and _SETEXT_UNDERLINE.fullmatch(leaf)
            )
        ):
            paragraph_context = "closed"
        elif in_container:
            paragraph_context = "container"
        elif (
            previous_reference
            and list_marker is None
            and (not reference_laziness or markdown_it_blocks)
        ):
            paragraph_context = "document"
        elif paragraph_context in ("container", "uncertain"):
            # A dedented line may still lazily continue the preceding container.
            paragraph_context = "uncertain"
        else:
            paragraph_context = "document"
        if marker_starts_leaf or (in_container and not matched_container and not open_container):
            outer_owner: _ParagraphOwner = (("list", content_column),) if content_column else ()
            open_container = outer_owner + explicit_prefixes
        elif same_leaf or (matched_container and prior_paragraph not in ("container", "uncertain")):
            nested_marker = LIST_MARKER_RE.match(container_line) if same_leaf else None
            if nested_marker is not None:
                compare_block_views = compare_block_views or _padded_ordered_one(
                    nested_marker["marker"]
                )
            _, inner_prefixes = _item_leaf_content(
                container_line,
                continuing_paragraph=same_leaf,
                allow_padded_ordered=allow_padded_ordered,
            )
            open_container = matched_container + inner_prefixes
        elif paragraph_context not in (
            "container",
            "uncertain",
        ) or not _may_continue_list_paragraph(container_line):
            outer_owner = (("list", content_column),) if content_column else ()
            if matched_container:
                _, inner_prefixes = _item_leaf_content(container_line)
                open_container = matched_container + inner_prefixes
            else:
                open_container = outer_owner + explicit_prefixes
        if paragraph_context == "document":
            document_paragraph = (
                index if previous_document_paragraph is None else previous_document_paragraph
            )
        indented_header = leaf.startswith("    ")
        if (
            paragraph_context in ("document", "container")
            and not begins_table
            and leaf.strip(" \t")
            and (
                not indented_header
                or (
                    not markdown_it_blocks
                    and (
                        prior_paragraph == "document"
                        or same_leaf
                        or (previous_reference and same_owner)
                    )
                )
            )
        ):
            has_pipe = "|" in leaf
            columns = len(_table_cells(leaf)) if has_pipe else 1
            possible_table_header = open_container, columns, has_pipe and not indented_header
            if "|" in masked_line and open_container and index + 1 < len(physical):
                parent_table_header = _parent_container_table_header(
                    masked_line, physical[index + 1].expandtabs(4), open_container
                )
                compare_block_views |= parent_table_header is not None
        lines.append(body)
    return tuple(lines), targets, document_sections, compare_block_views


def _unresolved_sections(
    baseline: bytes,
) -> tuple[list[str], int, tuple[tuple[tuple[str | None, ...], int], ...]]:
    """Locate the same document-level target under applicable block interpretations."""

    try:
        text = baseline.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise TemplateSyncMaterializationError("The checklist must be UTF-8.") from error
    if "\x00" in text:
        raise TemplateSyncMaterializationError("The checklist must contain UTF-8 text.")

    lines = markdown_lines(text, keepends=True)
    if next((line.strip() for line in lines if line.strip()), "") != CHECKLIST_TITLE:
        raise TemplateSyncMaterializationError("The checklist must have its documented title.")
    visible, targets, boundaries, compare_block_views = _visible_lines(text)
    views = [(visible, targets, boundaries)]
    if compare_block_views:
        for tables in (False, True):
            alternate_visible, alternate_targets, alternate_boundaries, _ = _visible_lines(
                text, markdown_it_blocks=True, tables=tables
            )
            views.append((alternate_visible, alternate_targets, alternate_boundaries))
        gfm_visible, gfm_targets, gfm_boundaries, _ = _visible_lines(
            text, tables=True, gfm_blocks=True
        )
        views.append((gfm_visible, gfm_targets, gfm_boundaries))
    if any(view[1] != targets for view in views[1:]):
        raise ChecklistStructureError(_AMBIGUOUS_SECTION)
    if len(targets) != 1:
        raise TemplateSyncMaterializationError(
            "The checklist must have one visible Unresolved Settings heading."
        )
    (heading,) = targets
    sections = []
    for visible, _, boundaries in views:
        section_end = min((index for index in boundaries if index > heading), default=len(lines))
        sections.append((visible, section_end))
    return lines, heading, tuple(sections)


def _task_rows(visible: tuple[str | None, ...], heading: int, end: int) -> dict[str, list[int]]:
    """Index both open and checked task headings in the live section."""

    rows: dict[str, list[int]] = {}
    for index in range(heading + 1, end):
        body = visible[index]
        if body is not None and body.startswith(("- [ ] ", "- [x] ", "- [X] ")):
            rows.setdefault(body[6:], []).append(index)
    return rows


def _deprecation_date(line: str | None) -> date | None:
    """Identify a valid date in the checked-in lock's deprecation evidence line."""

    match = _DEPRECATION_LINE.fullmatch(line) if line is not None else None
    if match is not None:
        try:
            return date.fromisoformat(match["observed"])
        except ValueError:
            pass
    return None


def _row_matches(
    visible: tuple[str | None, ...],
    end: int,
    positions: list[int],
    item_lines: list[str],
    *,
    recorded_follow_up: bool = False,
) -> bool:
    """Match the actual visible route and its full evidence inside the section."""

    if len(positions) != 1 or positions[0] + len(item_lines) > end:
        return False
    actual = visible[positions[0] : positions[0] + len(item_lines)]
    for found, expected in zip(actual, item_lines, strict=True):
        if found == expected:
            continue
        if recorded_follow_up:
            if expected == _NEW_FOLLOW_UP_STATE and found in _FOLLOW_UP_STATES:
                continue
            found_date = _deprecation_date(found)
            expected_date = _deprecation_date(expected)
            if found_date is not None and expected_date is not None and found_date <= expected_date:
                continue
        return False
    if recorded_follow_up and _NEW_FOLLOW_UP_STATE in item_lines:
        for trailing in visible[positions[0] + len(item_lines) : end]:
            if trailing is not None and not trailing.strip():
                continue
            if trailing is None or not trailing.startswith("  - "):
                break
            if trailing.startswith(_FOLLOW_UP_STATE_PREFIX):
                return False
    return True


def recorded_checklist_items(repo_root: Path, rendered_items: tuple[str, ...]) -> tuple[bool, ...]:
    """Compare the known paths against one independent read of the actual checklist."""

    target = classify_repository_file(repo_root, DEFAULT_ADOPTION_TODO_PATH)
    item_lines = tuple(item.split("\n") for item in rendered_items)
    _, _, observations = _checklist_observations(
        target.bytes_content, item_lines, recorded_follow_up=True
    )
    return tuple(matches for _, matches in observations)


def _checklist_row(
    visible: tuple[str | None, ...],
    end: int,
    rows: dict[str, list[int]],
    item_lines: list[str],
    *,
    recorded_follow_up: bool = False,
) -> tuple[tuple[int, ...], bool]:
    positions = rows.get(item_lines[0][6:], [])
    return tuple(positions), _row_matches(
        visible, end, positions, item_lines, recorded_follow_up=recorded_follow_up
    )


def _checklist_observations(
    baseline: bytes,
    items: tuple[list[str], ...],
    *,
    recorded_follow_up: bool = False,
) -> tuple[list[str], int, tuple[tuple[tuple[int, ...], bool], ...]]:
    """Prove the requested rows have the same positions and evidence in each view."""

    lines, heading, sections = _unresolved_sections(baseline)
    views = []
    for visible, end in sections:
        rows = _task_rows(visible, heading, end)
        observations = tuple(
            _checklist_row(visible, end, rows, item, recorded_follow_up=recorded_follow_up)
            for item in items
        )
        views.append(observations)
    if any(view != views[0] for view in views[1:]):
        raise ChecklistStructureError(_AMBIGUOUS_SECTION)
    return lines, heading, views[0]


def _expected_checklist_bytes(baseline: bytes, item_lines: list[str]) -> bytes:
    """Splice one visible unchecked item into the unresolved section."""

    lines, heading, ((positions, matches),) = _checklist_observations(baseline, (item_lines,))
    if positions:
        if matches:
            return baseline
        raise TemplateSyncMaterializationError(
            "The unresolved section already contains this item title with different details or status."
        )

    offset = len("".join(lines[: heading + 1]).encode("utf-8"))
    if baseline.startswith(BOM_UTF8):
        offset += len(BOM_UTF8)
    suffix = baseline[offset:]
    heading_ending = lines[heading][len(line_body(lines[heading])) :]
    ending = heading_ending or next(
        (
            line[len(line_body(line)) :]
            for line in reversed(lines[:heading])
            if line.endswith(("\r", "\n"))
        ),
        "\n",
    )
    before = ending if heading_ending else ending * 2
    after = ending if heading_ending else ""
    if suffix and not suffix.startswith((b"\r", b"\n")):
        after += ending
    insertion = (before + ending.join(item_lines) + after).encode("utf-8")
    expected = baseline[:offset] + insertion + suffix
    _, expected_heading, ((_, expected_matches),) = _checklist_observations(expected, (item_lines,))
    if expected_heading != heading or not expected_matches:
        raise TemplateSyncMaterializationError(
            "The plan would not create one visible unchecked item in the unresolved section."
        )
    return expected


def plan_checklist_change(
    repo_root: Path, rendered_item: str, *, lock_inspected_on: date | None = None
) -> ChecklistChange:
    """Read the existing checklist and plan one exact insertion without writing."""

    item_lines = rendered_item.split("\n")
    if (
        not item_lines[0].startswith("- [ ] ")
        or not item_lines[0][6:].strip()
        or any(not line.startswith("  - ") for line in item_lines[1:])
        or any(markup in rendered_item for markup in ("\r", "\x00", "<!--", "-->"))
    ):
        raise TemplateSyncMaterializationError("Expected one rendered unchecked checklist item.")
    target = classify_repository_file(repo_root, DEFAULT_ADOPTION_TODO_PATH)
    expected = _expected_checklist_bytes(target.bytes_content, item_lines)
    scope = ChecklistChangeScope(
        item_sha256=hashlib.sha256(rendered_item.encode("utf-8")).hexdigest(),
        repository_root=str(repo_root.resolve()),
        destination=target.relative_path,
        baseline_sha256=hashlib.sha256(target.bytes_content).hexdigest(),
        expected_sha256=hashlib.sha256(expected).hexdigest(),
        mechanism=CHECKLIST_CHANGE_MECHANISM,
        lock_inspected_on=(lock_inspected_on or datetime.now(UTC).date()).isoformat(),
    )
    return ChecklistChange(scope=scope, baseline=target.bytes_content, expected=expected)


def _checklist_target(scope: ChecklistChangeScope) -> Path:
    """Resolve the original regular checklist target and reject Windows reparse points."""

    root = Path(scope.repository_root)
    if (
        not root.is_absolute()
        or str(root.resolve()) != scope.repository_root
        or scope.destination != DEFAULT_ADOPTION_TODO_PATH
        or scope.mechanism != CHECKLIST_CHANGE_MECHANISM
    ):
        raise TemplateSyncMaterializationError("The checklist scope does not name a valid target.")
    target = resolve_safe_repository_target_path(root, scope.destination, field_name="checklist")
    metadata = target.lstat()
    if not stat.S_ISREG(metadata.st_mode) or (
        getattr(metadata, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise TemplateSyncMaterializationError("The checklist must be an existing regular file.")
    return target


def _read_checklist(scope: ChecklistChangeScope) -> bytes:
    """Open the bound target separately for each byte-level observation."""

    return _checklist_target(scope).read_bytes()


def _replace_checklist(change: ChecklistChange) -> str:
    """Serialize cooperating writers and publish one prepared replacement."""

    target = _checklist_target(change.scope)
    lock = target.with_name(f".{target.name}.checklist-write.lock")
    with lock.open("xb"):
        pass
    temporary: Path | None = None
    try:
        with NamedTemporaryFile(
            dir=target.parent,
            prefix=f".{target.name}.checklist-write-",
            suffix=".tmp",
            delete=False,
        ) as stream:
            temporary = Path(stream.name)
            stream.write(change.expected)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.chmod(stat.S_IMODE(target.stat().st_mode))
        if _read_checklist(change.scope) != change.baseline:
            return "baseline_changed"
        os.replace(temporary, target)
        temporary = None
        return "replaced"
    finally:
        try:
            if temporary is not None:
                if os.name == "nt":
                    temporary.chmod(stat.S_IWRITE)
                temporary.unlink()
        finally:
            lock.unlink()


def apply_checklist_change(
    change: ChecklistChange,
    authorization: object,
    *,
    before_write: Callable[[ChecklistWriteAttempt], None] | None = None,
) -> ChecklistWriteAttempt:
    """Apply once after receiving the complete owner-approved scope from the caller."""

    attempt_id = str(uuid4())
    scope = change.scope
    when = datetime.now(UTC).isoformat()
    if not isinstance(authorization, dict) or authorization != asdict(scope):
        return ChecklistWriteAttempt(attempt_id, scope, when, "not_authorized")
    if (
        hashlib.sha256(change.baseline).hexdigest() != scope.baseline_sha256
        or hashlib.sha256(change.expected).hexdigest() != scope.expected_sha256
    ):
        return ChecklistWriteAttempt(
            attempt_id, scope, when, "stale", writer_error="Inconsistent checklist change bytes."
        )
    try:
        current = _read_checklist(scope)
    except (OSError, TemplateSyncMaterializationError) as error:
        detail = os_error_summary(error) if isinstance(error, OSError) else str(error)
        return ChecklistWriteAttempt(attempt_id, scope, when, "stale", writer_error=detail)
    if current != change.baseline:
        return ChecklistWriteAttempt(attempt_id, scope, when, "stale")
    if change.baseline == change.expected:
        return ChecklistWriteAttempt(attempt_id, scope, when, "already_present")
    attempt = ChecklistWriteAttempt(attempt_id, scope, when, "unknown")
    if before_write is not None:
        before_write(attempt)
    try:
        result = _replace_checklist(change)
    except (OSError, TemplateSyncMaterializationError) as error:
        detail = os_error_summary(error) if isinstance(error, OSError) else str(error)
        return replace(attempt, writer_status="raised", writer_error=detail)
    return replace(attempt, writer_status="returned", writer_return=result)


def reconcile_checklist_write(
    attempt: ChecklistWriteAttempt, *, expected_bytes: bytes | None = None
) -> ChecklistReadback:
    """Read the same checklist again without invoking the writer or altering the attempt."""

    when = datetime.now(UTC).isoformat()
    if attempt.writer_status == "not_authorized":
        return ChecklistReadback(attempt.attempt_id, when, "unknown")
    try:
        current = _read_checklist(attempt.scope)
    except (OSError, TemplateSyncMaterializationError) as error:
        detail = os_error_summary(error) if isinstance(error, OSError) else str(error)
        return ChecklistReadback(attempt.attempt_id, when, "unknown", read_error=detail)
    digest = hashlib.sha256(current).hexdigest()
    effect = _observed_effect(attempt, digest)
    difference = None
    if (
        effect == "different"
        and expected_bytes is not None
        and hashlib.sha256(expected_bytes).hexdigest() == attempt.scope.expected_sha256
    ):
        first = next(
            (
                index
                for index, (old, new) in enumerate(zip(expected_bytes, current, strict=False))
                if old != new
            ),
            min(len(expected_bytes), len(current)),
        )
        difference = ChecklistDifference(
            first,
            len(expected_bytes),
            len(current),
            expected_bytes.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
            == current.replace(b"\r\n", b"\n").replace(b"\r", b"\n"),
        )
    return ChecklistReadback(attempt.attempt_id, when, effect, digest, difference=difference)


def _observed_effect(attempt: ChecklistWriteAttempt, digest: str | None) -> ReadbackEffect:
    """Classify the observed bytes against the original baseline and intended change."""

    if digest is None or attempt.writer_status == "not_authorized":
        return "unknown"
    scope = attempt.scope
    if digest == scope.baseline_sha256:
        return "preexisting" if digest == scope.expected_sha256 else "unchanged"
    return "complete" if digest == scope.expected_sha256 else "different"
