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
_REFERENCE_DEFINITION = re.compile(r" {0,3}\[(?:\\.|[^\]\n])+\]:")
_PIPE_TABLE_DELIMITER = re.compile(r" {0,3}(?=[ :|\-]*\|)\|? *:?-+:? *(?:\| *:?-+:? *)*\|? *")
_NEIGHBORING_SECTION = re.compile(r" {0,3}#{1,2}(?:[ \t]+|$)")
_ATX_HEADING = re.compile(r" {0,3}#{1,6}(?:[ \t]+|$)")
_SETEXT_UNDERLINE = re.compile(r" {0,3}(?:=+|-+)[ \t]*")
_LAZY_SETEXT_LIKE_LINE = re.compile(r" {0,3}(?:=+|--) *")
_UNRESOLVED_ATX = re.compile(r" {0,3}##[ \t]+Unresolved Settings(?:[ \t]+#+)?[ \t]*")
_POSSIBLE_TARGET_HEADING = re.compile(r" {0,3}##[ \t]+.*Unresolved Settings")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_AMBIGUOUS_ORDERED_BOUNDARY = (
    "The checklist contains an ambiguous ordered list boundary."
    " Put a blank line before the numbered list."
)
_AMBIGUOUS_SECTION = (
    "Markdown structure makes the unresolved checklist item ambiguous."
    " Separate the surrounding table or list with blank lines."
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
        or _LAZY_SETEXT_LIKE_LINE.fullmatch(line)
        or not _starts_list_boundary(line)
    )


def _item_leaf_content(line: str) -> str:
    """Find the first block text within explicit list and quotation prefixes."""

    while line:
        _, end = consume_blockquote_prefix(line, allow_arbitrary_indent=False)
        if end:
            line = line[end:]
        elif marker := LIST_MARKER_RE.match(line):
            line = marker["rest"]
        else:
            break
    return line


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


def _visible_lines(
    text: str, *, container_tables: bool = False
) -> tuple[tuple[str | None, ...], set[int], set[int], bool]:
    """Keep physical lines while treating fences and HTML comments as opaque."""

    lines: list[str | None] = []
    targets: set[int] = set()
    document_sections: set[int] = set()
    document_paragraph: int | None = None
    latest_section = -1
    ambiguous_table = False
    fence: MarkdownFence | None = None
    in_comment = False
    comment_in_list = False
    comment_quote_depth = 0
    in_indented_code = False
    can_start_indented_code = True
    list_indent = 0
    bare_list_indent = 0
    paragraph_context: Literal["closed", "document", "container", "uncertain"] = "closed"
    uncertain_ordered_indent = 0
    opaque_until = -1
    possible_table_header: tuple[int, int] | None = None
    active_table: tuple[int, int] | None = None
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
            if _THEMATIC_BREAK.fullmatch(expanded):
                if (
                    not list_indent
                    and previous_document_paragraph is not None
                    and _SETEXT_UNDERLINE.fullmatch(expanded)
                ):
                    latest_section = previous_document_paragraph
                    document_sections.add(latest_section)
                paragraph_context = "closed"
                in_indented_code = False
                can_start_indented_code = True
                lines.append(line)
                continue
            content = expanded[list_indent:]
            if (in_indented_code or can_start_indented_code) and (
                content.startswith("    ") or (in_indented_code and not content.strip())
            ):
                in_indented_code = True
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
            if list_marker is not None and (
                len(list_label) > 1 and list_label[:-1].lstrip("0") != "1"
            ):
                if paragraph_context == "uncertain":
                    uncertain_ordered_indent = (
                        list_marker.end("marker") + 1
                        if list_marker["rest"].startswith(" ")
                        else list_marker.start("rest")
                    )
                    _uncertain_ordered_block_end(
                        list_marker["rest"], physical, index, uncertain_ordered_indent
                    )
                if paragraph_context in ("document", "uncertain"):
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
            if fence is None and (not list_label or list_marker is not None):
                fence = parse_markdown_fence_open(expanded, MARKDOWN_FENCE_CONTEXT)
            if fence is not None:
                if fence.list_content_indent is not None and not fence.quote_depth:
                    list_indent = list_indent or fence.list_content_indent
                paragraph_context = "closed"
                lines.append(None)
                continue
            if _RAW_HTML_BLOCK_START.match(expanded):
                raise ChecklistStructureError(
                    "The checklist contains a raw HTML block. Put HTML examples in fenced code blocks."
                )
            bare_marker = _BARE_LIST_MARKER.fullmatch(expanded) is not None
            if bare_marker:
                bare_list_indent = len(expanded.rstrip(" ")) + 1
            elif list_marker is not None and not list_indent:
                list_indent = list_marker.start("rest")

        visible = list(line)
        offset = 0
        inline_comment = False
        while offset < len(line):
            if in_comment:
                end = line.find("-->", offset)
                in_comment = end == -1
                stop = len(line) if in_comment else end + 3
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
                if comment_in_list and not comment_quote_depth:
                    prefix = prefix[list_indent:]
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
        if not in_container:
            if _NEIGHBORING_SECTION.match(body):
                latest_section = index
                document_sections.add(index)
                if _UNRESOLVED_ATX.fullmatch(body):
                    first_target = min(first_target, index)
                    targets.add(index)
            elif previous_document_paragraph is not None and _SETEXT_UNDERLINE.fullmatch(body):
                latest_section = previous_document_paragraph
                document_sections.add(latest_section)
        item_line = (
            body.expandtabs(4)[list_indent:]
            if list_indent and not line_is_outside_list_item(expanded, list_indent)
            else body.expandtabs(4)
        )
        leaf = _item_leaf_content(item_line) if in_container else item_line
        marker_starts_leaf = list_marker is not None and list_marker.start("rest") == list_indent
        if list_marker is not None and marker_starts_leaf:
            leaf = _item_leaf_content(list_marker["rest"])
        owner = list_indent, quote_depth
        begins_table = (
            in_container
            and not marker_starts_leaf
            and previous_table_header == owner
            and _PIPE_TABLE_DELIMITER.fullmatch(leaf)
        )
        continues_table = (
            previous_table == owner
            and not lazy_continuation
            and not marker_starts_leaf
            and bool(leaf.strip())
            and not _starts_list_boundary(leaf)
        )
        can_start_indented_code = not body.strip() or _ATX_HEADING.match(leaf) is not None
        if (
            prior_paragraph in ("document", "container", "uncertain")
            and not opened_in_comment
            and not in_comment
            and re.match(r" {4,}<!--", expanded[list_indent:])
        ):
            paragraph_context = prior_paragraph
            can_start_indented_code = False
        elif begins_table:
            ambiguous_table = True
            if container_tables:
                active_table = owner
                paragraph_context = "closed"
            else:
                paragraph_context = "container"
        elif container_tables and continues_table:
            active_table = owner
            paragraph_context = "closed"
        elif (
            can_start_indented_code
            or (bare_marker and prior_paragraph != "document")
            or opened_in_comment
            or in_comment
            or re.match(r" {0,3}<!--", expanded[list_indent:])
            or (not lazy_continuation and _THEMATIC_BREAK.fullmatch(leaf))
            or (
                not lazy_continuation
                and not marker_starts_leaf
                and prior_paragraph in ("document", "container")
                and _SETEXT_UNDERLINE.fullmatch(leaf)
            )
        ):
            paragraph_context = "closed"
        elif in_container:
            paragraph_context = "container"
        elif _PIPE_TABLE_DELIMITER.fullmatch(expanded) or (
            paragraph_context != "document" and _REFERENCE_DEFINITION.match(expanded)
        ):
            paragraph_context = "uncertain"
        elif paragraph_context in ("container", "uncertain"):
            # A dedented line may still lazily continue the preceding container.
            paragraph_context = "uncertain"
        else:
            paragraph_context = "document"
        if paragraph_context == "document":
            document_paragraph = (
                index if previous_document_paragraph is None else previous_document_paragraph
            )
        if paragraph_context == "container" and "|" in leaf and not begins_table:
            possible_table_header = owner
        lines.append(body)
    return tuple(lines), targets, document_sections, ambiguous_table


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
    visible, targets, boundaries, compare_container_tables = _visible_lines(text)
    views = [(visible, targets, boundaries)]
    if compare_container_tables:
        table_visible, table_targets, table_boundaries, _ = _visible_lines(
            text, container_tables=True
        )
        views.append((table_visible, table_targets, table_boundaries))
    sections = []
    target = None
    for visible, headings, boundaries in views:
        if len(headings) != 1:
            if len(views) > 1:
                raise ChecklistStructureError(_AMBIGUOUS_SECTION)
            raise TemplateSyncMaterializationError(
                "The checklist must have one visible Unresolved Settings heading."
            )
        (heading,) = headings
        if target is not None and target != heading:
            raise ChecklistStructureError(_AMBIGUOUS_SECTION)
        target = heading
        section_end = min((index for index in boundaries if index > heading), default=len(lines))
        sections.append((visible, section_end))
    assert target is not None
    return lines, target, tuple(sections)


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
