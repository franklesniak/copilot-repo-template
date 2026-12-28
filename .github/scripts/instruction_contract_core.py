"""Shared bounded static instruction-contract validation engine."""

from __future__ import annotations

import codecs
import hashlib
import json
import logging
import os
import posixpath
import re
import stat
import subprocess
import sys
import threading
import time
from array import array
from bisect import bisect_left, bisect_right
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from dataclasses import field as dataclass_field
from functools import cached_property
from html import unescape
from html.entities import html5
from itertools import groupby, pairwise, zip_longest
from math import isfinite
from pathlib import Path
from string import punctuation
from typing import Any, Literal, NoReturn, cast, overload
from unicodedata import category, normalize
from urllib.parse import SplitResult, unquote, urlsplit

import instruction_contract_support as support
from instruction_contract_support import (
    CLAUDE_ECMASCRIPT_SPACE,
    LIST_MARKER_RE,
    MARKDOWN_FENCE_CONTEXT,
    MarkdownFence,
    active_fence_content,
    consume_blockquote_prefix,
    expand_markdown_tabs,
    footnote_fence_rows,
    leading_policy_frontmatter_end,
    line_body,
    lines_outside_markdown_fences,
    markdown_lines,
    markdown_ordered_fence_guard,
    markdown_source_content,
    markdown_thematic_suffix,
    normalize_repository_path,
    parse_fence_close_from_content,
    parse_markdown_fence_open,
    read_repository_text,
)

MAXIMUM_INPUT_BYTES = 1024 * 1024


MAXIMUM_GIT_OUTPUT_BYTES = 1024 * 1024


MAXIMUM_CLAUDE_CONTAINER_STEPS = 64


GIT_TIMEOUT_SECONDS = 30


# The template-sync adapter also exposes the original low-level pattern.
CLAUDE_IMPORT_PATTERN = re.compile(
    r"(?m)(?<!\S)@(?P<target>(?!(?:claude|codex)(?=$|\s))[^\s<>]+)(?=$|\s)"
)
CLAUDE_IMPORT_SPACE = re.compile(rf"[{CLAUDE_ECMASCRIPT_SPACE}]")
CLAUDE_IMPORT_RUN = re.compile(rf"[^{CLAUDE_ECMASCRIPT_SPACE}<>]+")
CLAUDE_LEGACY_IMPORT_RUN = re.compile(r"[^\s\ufeff<>]+")
CLAUDE_RAW_LIST_IMPORT = re.compile(
    rf"(?:^|[{CLAUDE_ECMASCRIPT_SPACE}])@(?P<target>(?:[^{CLAUDE_ECMASCRIPT_SPACE}\\]|\\ )+)"
)
CLAUDE_ESCAPED_PUNCTUATION = re.compile(rf"\\[{re.escape(punctuation)}]")
CLAUDE_EXACT_COMMAND = re.compile(rf"(?:claude|codex)(?=$|[{CLAUDE_ECMASCRIPT_SPACE}])")
CLAUDE_LIST_ITEM_PREFIX = re.compile(r" {0,3}(?P<marker>[-+*]|[0-9]{1,9}[.)]) {1,4}")
CLAUDE_EMPTY_LIST_ITEM = re.compile(r" {0,3}(?P<marker>[-+*]|[0-9]{1,9}[.)])[ \t]*$")
CLAUDE_TAB_LIST_ITEM = re.compile(r" {0,3}(?:[-+*]|[0-9]{1,9}[.)])(?=\t)")
CLAUDE_INDENTED_CODE = re.compile(r"^(?: {4}| *\t)")
CLAUDE_AUTOLINK_DOMAIN = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
MARKDOWN_ANGLE_AUTOLINK = re.compile(
    r"<(?:[A-Za-z][A-Za-z0-9+.-]{1,31}:[^<>\x00-\x20]*"
    rf"|[A-Za-z0-9.!#$%&'*+/=?^_\x60{{|}}~-]+@{CLAUDE_AUTOLINK_DOMAIN}"
    rf"(?:\.{CLAUDE_AUTOLINK_DOMAIN})*)>"
)


POLICY_CELL_WORD = (
    r"[^|\u0009-\u000d\u001c-\u0020\u0085\u00a0\u1680"
    r"\u2000-\u200a\u2028-\u2029\u202f\u205f\u3000\ufeff]"
)


POLICY_CELL_PATTERN = re.compile(rf"^{POLICY_CELL_WORD}+(?: {POLICY_CELL_WORD}+)*(?![\s\S])")


POLICY_HEADING_PATTERN = re.compile(r"^#{1,6} [^\r\n]*[^ \t\r\n](?![\s\S])")


POLICY_HTML_LITERAL_START = re.compile(
    r"^ {0,3}<(?:pre|script|style|textarea)(?=[ \t>]|$)", re.IGNORECASE | re.ASCII
)


POLICY_HTML_LITERAL_END = re.compile(r"</(?:pre|script|style|textarea)>", re.IGNORECASE | re.ASCII)


_HTML_BLOCK_START_PREFIX = (
    r"^ {0,3}</?(?:address|article|aside|base|basefont|blockquote|body|caption|center|col|"
    r"colgroup|dd|details|dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer|form|frame|"
    r"frameset|h[1-6]|head|header|hr|html|iframe|legend|li|link|main|menu|menuitem|nav|"
    r"noframes|ol|optgroup|option|p|param|"
)
_HTML_BLOCK_START_SUFFIX = (
    r"|section|summary|table|tbody|td|tfoot|th|thead|title|tr|track|ul)(?=[ \t>]|/>|$)"
)
POLICY_HTML_BLOCK_START = re.compile(
    _HTML_BLOCK_START_PREFIX + "search" + _HTML_BLOCK_START_SUFFIX,
    re.IGNORECASE | re.ASCII,
)


POLICY_HTML_COMPLETE_TAG = re.compile(
    r"^ {0,3}(?:</[A-Za-z][A-Za-z0-9-]*[ \t]*>|"
    r"<(?![Pp][Rr][Ee](?=[ \t/>]))(?![Ss][Cc][Rr][Ii][Pp][Tt](?=[ \t/>]))"
    r"(?![Ss][Tt][Yy][Ll][Ee](?=[ \t/>]))(?![Tt][Ee][Xx][Tt][Aa][Rr][Ee][Aa](?=[ \t/>]))"
    r"[A-Za-z][A-Za-z0-9-]*(?:[ \t]+[A-Za-z_:][A-Za-z0-9_.:-]*"
    r"(?:[ \t]*=[ \t]*(?:[^ \t\"'=<>`]+|'[^']*'|\"[^\"]*\"))?)*[ \t]*/?>)[ \t]*$"
)


POLICY_HTML_BLANK_END = re.compile(r"^[ \t]*$")


POLICY_HTML_AMBIGUOUS_START = re.compile(
    r"^ {0,3}(?:<[Tt][Ee][Xx][Tt][Aa][Rr][Ee][Aa](?=[ \t>]|/>|$)|"
    r"</?(?:[Ss][Ee][Aa][Rr][Cc][Hh]|[Ss][Oo][Uu][Rr][Cc][Ee])(?=[ \t>]|/>|$)|<![a-z])"
)


POLICY_HTML_TEXTAREA_END = re.compile(r"</textarea>", re.IGNORECASE | re.ASCII)


POLICY_HTML_AMBIGUITY_PREFIX = "[unsupported HTML grammar] "


class InstructionContractValidationError(Exception):
    """Raised when instruction contract validation cannot produce a clean result."""


@dataclass(frozen=True)
class RequiredTable:
    """An exact ordered decision table in an operative Markdown section."""

    headers: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]


PolicyBlock = tuple[str, str | RequiredTable]


@dataclass(frozen=True)
class RequiredSection:
    """Complete ordered clauses and tables owned by one unique heading."""

    heading: str
    required_paragraphs: tuple[str, ...]
    required_tables: tuple[RequiredTable, ...]
    next_heading: str | None = None
    requires_modules: tuple[str, ...] = ()
    required_block_order: tuple[str, ...] = ()
    required_table_columns: tuple[str, ...] = ()


@dataclass(frozen=True)
class PolicyLineIndex:
    """Positions and next-heading offsets for one operative document only."""

    positions: dict[str, list[int]]
    next_headings: list[int]


@dataclass(frozen=True)
class InstructionContract:
    """Required anchors for one protected instruction file."""

    path: str
    requires_modules: tuple[str, ...]
    required_headings: tuple[str, ...]
    required_phrases: tuple[str, ...]
    required_sections: tuple[RequiredSection, ...] = ()


@dataclass(frozen=True)
class ProtectedGuideSectionObligation:
    """Protected-guide headings or phrases that are stale when modules are excluded."""

    key: str
    path: str
    target_modules: tuple[str, ...]
    stale_headings: tuple[str, ...]
    stale_phrases: tuple[str, ...]


@dataclass(frozen=True)
class ProtectedGuideReferenceObligation:
    """Protected-guide references that are stale when modules are excluded."""

    key: str
    path: str
    reference_kind: str
    target_modules: tuple[str, ...]
    target_path: str | None
    tokens: tuple[str, ...]


@dataclass(frozen=True)
class ProtectedGuideReferenceFinding:
    """A declared reference that remains after its target module is excluded."""

    path: str
    line_number: int
    contract_key: str
    reference_kind: str
    target: str
    target_path: str | None
    target_modules: tuple[str, ...]


@dataclass(frozen=True)
class InstructionContractWaiver:
    """A marker waiver for one missing instruction-contract anchor."""

    path: str
    anchor: str
    reason: str
    authorization_basis: str


@dataclass(frozen=True)
class MissingAnchor:
    """A required heading or phrase that was not found in a retained file."""

    path: str
    anchor_type: str
    anchor: str


@dataclass(frozen=True)
class StaleProtectedGuideSection:
    """A protected-guide heading or phrase that still describes an excluded module."""

    path: str
    contract_key: str
    anchor_type: str
    anchor: str
    target_modules: tuple[str, ...]


@dataclass(frozen=True)
class MissingFile:
    """A retained instruction contract whose file is absent without removal authorization."""

    path: str


@dataclass(frozen=True)
class AuthorizedRemoval:
    """A missing protected file skipped because marker authorization removed it."""

    path: str
    authorization_basis: str
    authorized_scope: str
    reason: str


@dataclass(frozen=True)
class SkippedContract:
    """A downstream contract skipped because its required modules are not retained."""

    path: str
    requires_modules: tuple[str, ...]


@dataclass(frozen=True)
class ActiveClaudeImport:
    """One active Claude file import in a governed shared instruction file."""

    path: str
    line: int
    target: str


@dataclass(frozen=True)
class ClaudeImportLine:
    """One visible Claude-import line and its Markdown paragraph identity."""

    source: str
    visible: str
    paragraph_id: int | None = None
    literal: bool = False
    fence_is_paragraph_text: bool = False
    raw_list_text: bool = False
    html_code_end: int | None = None


@dataclass(frozen=True)
class TrackedClaudeLocalMemory:
    """One exact-basename Claude local-memory path found in the Git index."""

    path: str


RequiredPhraseMode = Literal["structural", "rendered"]
INSTRUCTION_PROFILE_PATH = ".github/instruction-profile.yml"
INSTRUCTION_PROFILE_SCHEMA = "schemas/instruction-profile.schema.json"
RENDERED_REQUIRED_PHRASE_EXPLANATION = (
    "A required phrase counts in the structural input or in both live source rows "
    "and rendered text within one eligible content unit with trusted source positions; "
    "hidden metadata and excluded rows do not count."
)


class GitInventoryCommandError(InstructionContractValidationError):
    """Keep a Git command's failure kind separate from its local diagnostic."""

    def __init__(self, message: str, exit_code: int, *, unexpected_stderr: bool) -> None:
        super().__init__(message)
        self.exit_code = exit_code
        self.unexpected_stderr = unexpected_stderr


def parse_required_phrase_mode(value: object) -> RequiredPhraseMode:
    """Accept only the exact authoritative repository phrase modes."""
    if isinstance(value, str) and value in {"structural", "rendered"}:
        return cast(RequiredPhraseMode, value)
    raise InstructionContractValidationError(
        "required_phrase_mode must be exactly 'structural' or 'rendered'."
    )


@dataclass(frozen=True)
class RenderedPhraseDiagnostic:
    """A required-render prerequisite or source-evidence failure."""

    path: str | None
    message: str


class RawHtmlInspectionError(InstructionContractValidationError):
    """An authoring check could not finish within its source and work limits."""


@dataclass(frozen=True)
class RawHtmlFinding:
    """A non-waivable file-authoring finding at an original source position."""

    path: str
    line: int
    column: int
    kind: Literal["raw-html", "invalid-comment", "inspection-error"]
    preview: str

    def render(self) -> str:
        """Render a bounded single-line location, diagnostic and repair."""
        location = f"{self.path}:{self.line}:{self.column}"
        if self.kind == "inspection-error":
            return f"{location}: raw HTML authoring check could not finish: {self.preview}"
        if self.kind == "invalid-comment":
            repair = "Repair the HTML comment or show it as a code example."
        else:
            repair = "Use Markdown formatting or show the HTML as a code example."
        return f"{location}: {self.kind}: {self.preview}. {repair}"


@dataclass(frozen=True)
class InstructionContractReport:
    """Instruction contract validation details to print for the operator."""

    mode: str
    contracts_checked: tuple[InstructionContract, ...]
    skipped_contracts: tuple[SkippedContract, ...]
    missing_files: tuple[MissingFile, ...]
    missing_anchors: tuple[MissingAnchor, ...]
    stale_protected_guide_sections: tuple[StaleProtectedGuideSection, ...]
    applied_waivers: tuple[InstructionContractWaiver, ...]
    applied_protected_guide_waivers: tuple[support.ProtectedGuideContractWaiver, ...]
    authorized_removals: tuple[AuthorizedRemoval, ...]
    warnings: tuple[str, ...]
    active_claude_imports: tuple[ActiveClaudeImport, ...] = ()
    tracked_claude_local_memory: tuple[TrackedClaudeLocalMemory, ...] = ()
    tracked_claude_local_memory_inventory_applicable: bool = True
    stale_protected_guide_references: tuple[ProtectedGuideReferenceFinding, ...] = ()
    required_phrase_mode: RequiredPhraseMode = "structural"
    rendered_phrase_diagnostics: tuple[RenderedPhraseDiagnostic, ...] = ()
    raw_html_findings: tuple[RawHtmlFinding, ...] = ()
    unapplied_waiver_advisories: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        """Reject an invalid or contradictory phrase-report context."""
        parse_required_phrase_mode(self.required_phrase_mode)
        if self.required_phrase_mode == "structural" and self.rendered_phrase_diagnostics:
            raise InstructionContractValidationError(
                "The structural report cannot contain rendered phrase diagnostics."
            )

    @property
    def has_failures(self) -> bool:
        """Return whether validation found unwaived failures.

        A failure is any unwaived contract failure, active Claude import, or
        tracked Claude local-memory path.
        """
        return bool(
            self.missing_files
            or self.missing_anchors
            or self.stale_protected_guide_sections
            or self.stale_protected_guide_references
            or self.active_claude_imports
            or self.tracked_claude_local_memory
            or self.rendered_phrase_diagnostics
            or self.raw_html_findings
        )


def load_schema_validated_yaml(
    document_path: Path,
    schema_path: Path,
    repo_root: Path,
) -> dict[str, Any]:
    """Load a YAML mapping and validate it against a JSON Schema."""
    document = support.load_yaml_mapping(
        document_path, repo_root, maximum_bytes=MAXIMUM_INPUT_BYTES
    )
    schema = support.load_json_mapping(schema_path, repo_root, maximum_bytes=MAXIMUM_INPUT_BYTES)
    support.validate_schema(document, schema, document_path, repo_root)
    return document


def load_instruction_profile(repo_root: Path) -> dict[str, Any]:
    """Read the sole repository instruction profile from its canonical path."""
    refuse_misspelled_inputs(repo_root, (INSTRUCTION_PROFILE_PATH, INSTRUCTION_PROFILE_SCHEMA))
    path = support.resolve_repo_path(repo_root, INSTRUCTION_PROFILE_PATH)
    document = support.load_yaml_mapping(
        path, repo_root, maximum_bytes=MAXIMUM_INPUT_BYTES, instruction_profile=True
    )
    schema = support.load_json_mapping(
        support.resolve_repo_path(repo_root, INSTRUCTION_PROFILE_SCHEMA),
        repo_root,
        maximum_bytes=MAXIMUM_INPUT_BYTES,
    )
    support.validate_schema(document, schema, path, repo_root)
    parse_required_phrase_mode(document.get("required_phrase_mode", "structural"))
    if document["mode"] == "marker" and document["context"] == "upstream-template":
        marker = ".template-sync/marker.yml"
        refuse_misspelled_inputs(repo_root, (marker,))
        if (repo_root / marker).exists():
            raise InstructionContractValidationError(
                "Conflicting modes: the upstream-template profile cannot coexist with a downstream marker."
            )
    return document


def normalize_policy_paragraph(text: str) -> str:
    """Fold supported ASCII wrapping while retaining other literal characters."""
    return re.sub(r"[ \t\r\n]+", " ", text).strip(" ")


def _required_string_list(
    raw_contract: dict[str, object],
    field_name: str,
) -> tuple[str, ...]:
    """Return a tuple from an optional schema-validated string list."""
    values = raw_contract.get(field_name, [])
    if not isinstance(values, list):
        path_value = raw_contract.get("path")
        path = path_value if isinstance(path_value, str) else "<unknown>"
        raise InstructionContractValidationError(f"{path} {field_name} must be a string list.")
    string_values: list[str] = []
    for value in cast(list[object], values):
        if not isinstance(value, str):
            path_value = raw_contract.get("path")
            path = path_value if isinstance(path_value, str) else "<unknown>"
            raise InstructionContractValidationError(f"{path} {field_name} must be a string list.")
        string_values.append(value)
    return tuple(string_values)


def parse_required_sections(
    raw_contract: dict[str, object],
) -> tuple[RequiredSection, ...]:
    """Reject ambiguous normalized paragraphs and table shapes in section contracts."""
    sections: list[RequiredSection] = []
    headings: set[str] = set()
    successor_owners: dict[str | None, str] = {}
    for raw in cast(list[dict[str, Any]], raw_contract.get("required_sections", [])):
        heading = cast(str, raw["heading"])
        next_heading = cast(str | None, raw["next_heading"])
        for field, value in (("heading", heading), ("next_heading", next_heading)):
            if (value is None and field == "heading") or (
                value is not None and POLICY_HEADING_PATTERN.fullmatch(value) is None
            ):
                raise InstructionContractValidationError(
                    f"Noncanonical contract {field}: {value!r}"
                )
        if heading in headings:
            raise InstructionContractValidationError(f"Duplicate required section: {heading}")
        headings.add(heading)
        if next_heading == heading:
            raise InstructionContractValidationError(f"Self-successor section: {heading}")
        if next_heading in successor_owners:
            raise InstructionContractValidationError(
                f"Shared section successor {next_heading!r}: "
                f"{successor_owners[next_heading]} and {heading}"
            )
        successor_owners[next_heading] = heading
        requires_modules = _required_string_list(raw, "requires_modules")
        if "requires_modules" in raw and (
            not requires_modules or len(set(requires_modules)) != len(requires_modules)
        ):
            raise InstructionContractValidationError(
                f"Section requires_modules must be nonempty and unique: {heading}"
            )
        paragraphs = _required_string_list(raw, "required_paragraphs")
        normalized_paragraphs = [normalize_policy_paragraph(value) for value in paragraphs]
        if any(not value or value.isspace() for value in normalized_paragraphs):
            raise InstructionContractValidationError(
                f"Empty normalized contract paragraph: {heading}"
            )
        if len(set(normalized_paragraphs)) != len(normalized_paragraphs):
            raise InstructionContractValidationError(
                f"Duplicate normalized contract paragraph: {heading}"
            )
        tables: list[RequiredTable] = []
        for table in cast(list[dict[str, Any]], raw.get("required_tables", [])):
            headers = tuple(cast(list[str], table["headers"]))
            rows = tuple(tuple(row) for row in cast(list[list[str]], table["rows"]))
            if any(
                POLICY_CELL_PATTERN.fullmatch(cell) is None
                for row in (headers, *rows)
                for cell in row
            ):
                raise InstructionContractValidationError(
                    f"Noncanonical contract table cell: {heading}"
                )
            if any(len(row) != len(headers) for row in rows):
                raise InstructionContractValidationError(f"Ragged contract table: {heading}")
            if len({row[0] for row in rows}) != len(rows):
                raise InstructionContractValidationError(f"Duplicate table condition: {heading}")
            tables.append(RequiredTable(headers, rows))
        if len(set(tables)) != len(tables):
            raise InstructionContractValidationError(f"Duplicate contract table: {heading}")
        columns = _required_string_list(raw, "required_table_columns")
        if "required_table_columns" in raw and (
            not columns
            or len(set(columns)) != len(columns)
            or any(POLICY_CELL_PATTERN.fullmatch(column) is None for column in columns)
        ):
            raise InstructionContractValidationError(f"Invalid required table columns: {heading}")
        block_order = _required_string_list(raw, "required_block_order")
        if "required_block_order" in raw and (
            any(kind not in {"paragraph", "table"} for kind in block_order)
            or block_order.count("paragraph") != len(paragraphs)
            or block_order.count("table") != len(tables)
        ):
            raise InstructionContractValidationError(
                f"Block order must match paragraph and table counts: {heading}"
            )
        sections.append(
            RequiredSection(
                heading,
                paragraphs,
                tuple(tables),
                next_heading,
                requires_modules,
                block_order,
                columns,
            )
        )
    successors = {section.heading: section.next_heading for section in sections}
    completed: set[str] = set()
    for section in sections:
        visited: set[str] = set()
        successor: str | None = section.heading
        while successor in successors and successor not in completed:
            assert successor is not None
            if successor in visited:
                raise InstructionContractValidationError(
                    f"Cyclic section successor chain: {section.heading}"
                )
            visited.add(successor)
            successor = successors[successor]
        completed.update(visited)
    return tuple(sections)


def parse_contracts(
    contracts_document: dict[str, Any],
    manifest_modules: set[str],
) -> tuple[InstructionContract, ...]:
    """Extract normalized instruction contracts from a schema-validated document."""
    raw_contracts = contracts_document.get("instruction_contracts")
    if not isinstance(raw_contracts, list):
        raise InstructionContractValidationError("instruction_contracts must be a list.")
    raw_contracts = cast(list[object], raw_contracts)

    contracts: list[InstructionContract] = []
    seen_paths: set[str] = set()
    for raw_contract in raw_contracts:
        if not isinstance(raw_contract, dict):
            raise InstructionContractValidationError("Each instruction contract must be a mapping.")
        raw_contract = cast(dict[str, object], raw_contract)

        raw_path = raw_contract.get("path")
        if not isinstance(raw_path, str):
            raise InstructionContractValidationError("Each instruction contract must define path.")
        path, is_directory = normalize_repository_path(
            raw_path,
            "instruction_contracts[].path",
        )
        if is_directory:
            raise InstructionContractValidationError(
                f"instruction_contracts[].path must reference a file, not a directory: {raw_path}"
            )
        if path in seen_paths:
            raise InstructionContractValidationError(f"Duplicate instruction contract path: {path}")
        seen_paths.add(path)

        requires_modules = _required_string_list(raw_contract, "requires_modules")
        if not requires_modules:
            raise InstructionContractValidationError(f"{path} requires_modules must not be empty.")
        unknown_modules = set(requires_modules) - manifest_modules
        if unknown_modules:
            raise InstructionContractValidationError(
                f"{path} references unknown manifest module(s): "
                + ", ".join(sorted(unknown_modules))
            )

        required_headings = _required_string_list(raw_contract, "required_headings")
        required_phrases = _required_string_list(raw_contract, "required_phrases")
        required_sections = parse_required_sections(raw_contract)
        for section in required_sections:
            unknown_section_modules = set(section.requires_modules) - manifest_modules
            if unknown_section_modules:
                raise InstructionContractValidationError(
                    f"{path}: {section.heading} references unknown manifest module(s): "
                    + ", ".join(sorted(unknown_section_modules))
                )
        if not required_headings and not required_phrases and not required_sections:
            raise InstructionContractValidationError(
                f"{path} must define at least one required heading, phrase, or section."
            )

        contracts.append(
            InstructionContract(
                path=path,
                requires_modules=requires_modules,
                required_headings=required_headings,
                required_phrases=required_phrases,
                required_sections=required_sections,
            )
        )
    return tuple(contracts)


def validate_protected_guide_obligation_keys(
    contracts_document: dict[str, Any],
) -> None:
    """Keep the type-less marker waiver identity unique across obligation families."""
    family_keys: list[set[tuple[str, str]]] = []
    for kind in ("section", "reference"):
        field = f"protected_guide_{kind}_obligations"
        raw_obligations = contracts_document.get(field, [])
        if not isinstance(raw_obligations, list):
            raise InstructionContractValidationError(f"{field} must be a list.")
        keys: set[tuple[str, str]] = set()
        for raw_obligation in raw_obligations:
            if not isinstance(raw_obligation, dict):
                raise InstructionContractValidationError(
                    f"Each protected guide {kind} obligation must be a mapping."
                )
            key = raw_obligation.get("key")
            raw_path = raw_obligation.get("path")
            if not isinstance(key, str) or not isinstance(raw_path, str):
                raise InstructionContractValidationError(
                    f"Each protected guide {kind} obligation must define key and path."
                )
            path, is_directory = normalize_repository_path(raw_path, f"{field}[].path")
            if is_directory:
                raise InstructionContractValidationError(
                    f"{field}[].path must reference a file, not a directory: {raw_path}"
                )
            keys.add((path, key))
        family_keys.append(keys)
    duplicate_keys = family_keys[0] & family_keys[1]
    if duplicate_keys:
        formatted_keys = ", ".join(f"({path}, {key})" for path, key in sorted(duplicate_keys))
        raise InstructionContractValidationError(
            "Duplicate protected-guide obligation (path, key) pair(s) across section "
            f"and reference types: {formatted_keys}"
        )


def parse_protected_guide_section_obligations(
    contracts_document: dict[str, Any],
    manifest_modules: set[str],
) -> tuple[ProtectedGuideSectionObligation, ...]:
    """Extract protected-guide stale-section obligations from a contract document."""
    raw_obligations = contracts_document.get("protected_guide_section_obligations", [])
    if not isinstance(raw_obligations, list):
        raise InstructionContractValidationError(
            "protected_guide_section_obligations must be a list."
        )

    obligations: list[ProtectedGuideSectionObligation] = []
    seen_keys: set[tuple[str, str]] = set()
    duplicate_keys: set[tuple[str, str]] = set()
    for raw_obligation in cast(list[object], raw_obligations):
        if not isinstance(raw_obligation, dict):
            raise InstructionContractValidationError(
                "Each protected guide section obligation must be a mapping."
            )
        raw_obligation = cast(dict[str, object], raw_obligation)

        key = raw_obligation.get("key")
        raw_path = raw_obligation.get("path")
        if not isinstance(key, str) or not isinstance(raw_path, str):
            raise InstructionContractValidationError(
                "Each protected guide section obligation must define key and path."
            )
        path, is_directory = normalize_repository_path(
            raw_path,
            "protected_guide_section_obligations[].path",
        )
        if is_directory:
            raise InstructionContractValidationError(
                "protected_guide_section_obligations[].path must reference a file, "
                f"not a directory: {raw_path}"
            )

        obligation_key = (path, key)
        if obligation_key in seen_keys:
            duplicate_keys.add(obligation_key)
        seen_keys.add(obligation_key)

        target_modules = _required_string_list(raw_obligation, "target_modules")
        if not target_modules:
            raise InstructionContractValidationError(f"{path} target_modules must not be empty.")
        unknown_modules = set(target_modules) - manifest_modules
        if unknown_modules:
            raise InstructionContractValidationError(
                f"{path} protected guide section obligation {key} references unknown "
                "manifest module(s): " + ", ".join(sorted(unknown_modules))
            )

        stale_headings = _required_string_list(raw_obligation, "stale_headings")
        stale_phrases = _required_string_list(raw_obligation, "stale_phrases")
        if not stale_headings and not stale_phrases:
            raise InstructionContractValidationError(
                f"{path} protected guide section obligation {key} must define at least "
                "one stale heading or phrase."
            )

        obligations.append(
            ProtectedGuideSectionObligation(
                key=key,
                path=path,
                target_modules=target_modules,
                stale_headings=stale_headings,
                stale_phrases=stale_phrases,
            )
        )

    if duplicate_keys:
        formatted_keys = ", ".join(f"({path}, {key})" for path, key in sorted(duplicate_keys))
        raise InstructionContractValidationError(
            "Duplicate protected_guide_section_obligations (path, key) pair(s): "
            f"{formatted_keys}"
        )
    validate_protected_guide_obligation_keys(contracts_document)
    return tuple(obligations)


def parse_protected_guide_reference_obligations(
    contracts_document: dict[str, Any],
    manifest_modules: set[str],
) -> tuple[ProtectedGuideReferenceObligation, ...]:
    """Extract protected-guide stale-reference obligations from a contract document."""
    raw_obligations = contracts_document.get("protected_guide_reference_obligations", [])
    if not isinstance(raw_obligations, list):
        raise InstructionContractValidationError(
            "protected_guide_reference_obligations must be a list."
        )

    obligations: list[ProtectedGuideReferenceObligation] = []
    seen_keys: set[tuple[str, str]] = set()
    duplicate_keys: set[tuple[str, str]] = set()
    for raw_obligation in cast(list[object], raw_obligations):
        if not isinstance(raw_obligation, dict):
            raise InstructionContractValidationError(
                "Each protected guide reference obligation must be a mapping."
            )
        raw_obligation = cast(dict[str, object], raw_obligation)

        key = raw_obligation.get("key")
        raw_path = raw_obligation.get("path")
        reference_kind = raw_obligation.get("reference_kind")
        if (
            not isinstance(key, str)
            or not isinstance(raw_path, str)
            or not isinstance(reference_kind, str)
        ):
            raise InstructionContractValidationError(
                "Each protected guide reference obligation must define key, path, "
                "and reference_kind."
            )
        path, is_directory = normalize_repository_path(
            raw_path,
            "protected_guide_reference_obligations[].path",
        )
        if is_directory:
            raise InstructionContractValidationError(
                "protected_guide_reference_obligations[].path must reference a file, "
                f"not a directory: {raw_path}"
            )

        obligation_key = (path, key)
        if obligation_key in seen_keys:
            duplicate_keys.add(obligation_key)
        seen_keys.add(obligation_key)

        target_modules = _required_string_list(raw_obligation, "target_modules")
        if not target_modules:
            raise InstructionContractValidationError(f"{path} target_modules must not be empty.")
        unknown_modules = set(target_modules) - manifest_modules
        if unknown_modules:
            raise InstructionContractValidationError(
                f"{path} protected guide reference obligation {key} references unknown "
                "manifest module(s): " + ", ".join(sorted(unknown_modules))
            )

        target_path = None
        raw_target_path = raw_obligation.get("target_path")
        if raw_target_path is not None:
            if not isinstance(raw_target_path, str):
                raise InstructionContractValidationError(
                    f"{path} protected guide reference obligation {key} target_path "
                    "must be a string."
                )
            target_path, target_is_directory = normalize_repository_path(
                raw_target_path,
                "protected_guide_reference_obligations[].target_path",
            )
            if target_is_directory:
                raise InstructionContractValidationError(
                    "protected_guide_reference_obligations[].target_path must reference "
                    f"a file, not a directory: {raw_target_path}"
                )

        tokens = _required_string_list(raw_obligation, "tokens")
        if reference_kind == "markdown-relative-link" and target_path is None:
            raise InstructionContractValidationError(
                f"{path} protected guide reference obligation {key} must define target_path."
            )
        if reference_kind in {"absolute-url", "prose-reference"} and not tokens:
            raise InstructionContractValidationError(
                f"{path} protected guide reference obligation {key} must define tokens."
            )

        obligations.append(
            ProtectedGuideReferenceObligation(
                key=key,
                path=path,
                reference_kind=reference_kind,
                target_modules=target_modules,
                target_path=target_path,
                tokens=tokens,
            )
        )

    if duplicate_keys:
        formatted_keys = ", ".join(f"({path}, {key})" for path, key in sorted(duplicate_keys))
        raise InstructionContractValidationError(
            "Duplicate protected_guide_reference_obligations (path, key) pair(s): "
            f"{formatted_keys}"
        )
    validate_protected_guide_obligation_keys(contracts_document)
    return tuple(obligations)


def read_instruction_file(
    repo_root: Path, relative_path: str, *, preserve_newlines: bool = False
) -> str | None:
    """Return instruction file text, or ``None`` when the file is absent."""
    path = support.resolve_repo_path(repo_root, relative_path)
    if not path.exists():
        return None
    if not path.is_file():
        raise InstructionContractValidationError(f"{relative_path} is not a regular file.")
    return read_repository_text(
        path, repo_root, maximum_bytes=MAXIMUM_INPUT_BYTES, preserve_newlines=preserve_newlines
    )


def find_waiver(
    waivers: tuple[InstructionContractWaiver, ...],
    path: str,
    anchor: str,
) -> InstructionContractWaiver | None:
    """Return a waiver that matches ``path`` and ``anchor``, if present."""
    for waiver in waivers:
        if waiver.path == path and waiver.anchor == anchor:
            return waiver
    return None


def format_waiver_advisory_value(value: str) -> str:
    """Represent a marker field on a bounded terminal line."""
    max_display_length = 240
    if len(value) > max_display_length:
        return "<value exceeds display limit>"
    if ("//" in value and "@" in value) or re.search(
        r"(?i)(?:authorization|password|passwd|passphrase|token|secret|credential|"
        r"""(?:api|access|private)[_-]?key)[\w-]*['"]?\s*[:=]""",
        value,
    ):
        return "<potentially sensitive value>"
    escaped = ascii(value)
    return escaped if len(escaped) <= max_display_length else "<value exceeds display limit>"


def find_protected_guide_waiver(
    waivers: tuple[support.ProtectedGuideContractWaiver, ...],
    *,
    path: str,
    contract_key: str,
    target_modules: tuple[str, ...],
    target_path: str | None = None,
) -> support.ProtectedGuideContractWaiver | None:
    """Return a matching protected-guide waiver, if present."""
    target_module_set = set(target_modules)
    for waiver in waivers:
        if waiver.path != path or waiver.contract_key != contract_key:
            continue
        if target_path is not None and waiver.target_path == target_path:
            return waiver
        if waiver.target_module is not None and waiver.target_module in target_module_set:
            return waiver
    return None


def authorized_removal_for(
    protected_decisions: tuple[support.ProtectedFileDecision, ...],
    path: str,
) -> AuthorizedRemoval | None:
    """Return authorized removal details for an absent protected file, if present."""
    for protected_decision in protected_decisions:
        if (
            protected_decision.path == path
            and protected_decision.decision == support.REMOVAL_DECISION
        ):
            return AuthorizedRemoval(
                path=path,
                authorization_basis=protected_decision.authorization_basis or "",
                authorized_scope=protected_decision.authorized_scope or "",
                reason=protected_decision.reason or "",
            )
    return None


def protected_guide_obligation_applies(
    obligation_target_modules: tuple[str, ...],
    included_modules: set[str],
) -> bool:
    """Return whether a protected-guide obligation is stale for retained modules."""
    return set(obligation_target_modules).isdisjoint(included_modules)


def strip_fenced_code_blocks(text: str, *, consume_initial_bom: bool = False) -> str:
    """Return ``text`` with CommonMark fenced code blocks removed.

    Required anchors must appear as live Markdown content; example anchors
    nested in a fenced code block should not satisfy the contract.
    """
    return "\n".join(
        line
        for _line_number, line in lines_outside_markdown_fences(
            text,
            fence_context=MARKDOWN_FENCE_CONTEXT,
            markdown_document=True,
            consume_initial_bom=consume_initial_bom,
        )
    )


def heading_is_present(text: str, heading: str) -> bool:
    """Return whether ``heading`` appears as a CommonMark ATX heading line.

    Per CommonMark, an ATX heading may have 0-3 leading spaces of indentation;
    lines with 4+ leading spaces or any leading tab character are indented code
    blocks rather than headings and cannot satisfy the contract.
    """
    for line in markdown_lines(text):
        leading_spaces = 0
        has_leading_tab = False
        for ch in line:
            if ch == " ":
                leading_spaces += 1
            elif ch == "\t":
                has_leading_tab = True
                break
            else:
                break
        if has_leading_tab or leading_spaces > 3:
            continue
        if line[leading_spaces:].rstrip(" \t") == heading:
            return True
    return False


def is_policy_heading(line: str) -> bool:
    """Recognize live ATX boundaries, including an empty heading or a tab separator."""
    return re.match(r"^ {0,3}#{1,6}(?:[ \t]|$)", line) is not None


POLICY_THEMATIC_BREAK = re.compile(r" {0,3}(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})")


def is_policy_thematic_break(line: str, start: int = 0) -> bool:
    """Recognize a thematic break without promoting four-space paragraph content."""
    return POLICY_THEMATIC_BREAK.fullmatch(line, start) is not None


def starts_policy_list(line: str) -> bool:
    """Recognize a list outside a quote, including empty items and arbitrary starts."""
    return re.match(r"^ {0,3}(?:[-+*]|[0-9]{1,9}[.)])(?:[ \t]|$)", line) is not None


def policy_list_content_indent(line: str) -> int | None:
    """Return a top-level item's content margin, including empty/tabbed items.

    Padding beyond four columns starts item code and uses a one-column margin.
    The scanner retains potential nested content; it does not parse that code.
    """
    expanded = expand_markdown_tabs(line)
    marker = re.match(r"^ {0,3}(?:[-+*]|[0-9]{1,9}[.)])(?= |$)", expanded)
    if marker is None or is_policy_thematic_break(line):
        return None
    rest = expanded[marker.end() :]
    padding = len(rest) - len(rest.lstrip(" "))
    return marker.end() + (padding if rest.strip(" \t") and 1 <= padding <= 4 else 1)


def quoted_policy_paragraph(line: str, was_paragraph: bool) -> bool | None:
    """Classify a quoted leaf; None means unsupported syntax must fail closed.

    Paragraphs and simple list paragraphs can continue lazily. Structural leaves
    cannot. Ambiguous HTML, table, or mixed nested containers are not guessed.
    """
    _depth, source_offset = consume_blockquote_prefix(line)
    source_content = line[source_offset:]
    prefix = re.match(r"[ \t]*(?:[-+*]|[0-9]{1,9}[.)])?[ \t]*", source_content)
    assert prefix is not None
    if "\t" in prefix.group():
        # Nested container tab columns need a full block parser. Keep the
        # original ambiguous region visible instead of guessing laziness.
        return None
    expanded = expand_markdown_tabs(line)
    _depth, offset = consume_blockquote_prefix(expanded)
    content = expanded[offset:]
    if is_policy_thematic_break(content):
        return False
    item = LIST_MARKER_RE.match(content)
    if item is not None:
        if item.group("rest").startswith(" "):
            # More than four padding columns begin item code, not a paragraph.
            return False
        content = item.group("rest")
        if consume_blockquote_prefix(content)[0] or starts_policy_list(content):
            return None
        was_paragraph = False
    elif starts_policy_list(content):
        return False if re.fullmatch(r" {0,3}(?:[-+*]|[0-9]{1,9}[.)])[ \t]*", content) else None
    if not content.strip(" \t") or is_policy_heading(content) or is_policy_thematic_break(content):
        return False
    if re.match(r"^(?: {4}| *\t)", content):
        return was_paragraph
    if was_paragraph and re.fullmatch(r" {0,3}(?:=+|-+)[ \t]*", content):
        return False
    if not was_paragraph and content.lstrip(" ").startswith("["):
        # A reference definition can span lines and cannot establish laziness.
        # Keep ambiguous new leaves visible instead of guessing their grammar.
        return None
    if content.lstrip(" ").startswith("<") or "|" in content:
        return None
    return True


def policy_code_span_ends(
    lines: list[str], footnote_rows: Collection[int] = ()
) -> dict[tuple[int, int], tuple[int, int]]:
    """Index nearest equal-width backtick runs without rescanning paragraph tails.

    Each line and run is visited once in reverse order. Block starts prevent
    earlier paragraphs from consuming their delimiters; same-line spans remain
    supported. Unmatched runs have no entry and remain literal in the scanner.
    """
    ends: dict[tuple[int, int], tuple[int, int]] = {}
    next_runs: dict[int, tuple[int, int]] = {}
    for row in range(len(lines) - 1, -1, -1):
        if row in footnote_rows:
            next_runs.clear()
            continue
        line = lines[row]
        for run in reversed(list(re.finditer(r"`+", line))):
            width = run.end() - run.start()
            if width in next_runs:
                ends[(row, run.start())] = next_runs[width]
            # An escaped first backtick leaves the remaining run as an opener.
            # Inside a span, however, only the whole raw run can close it.
            if width > 1 and width - 1 in next_runs:
                ends[(row, run.start() + 1)] = next_runs[width - 1]
            next_runs[width] = (row, run.end())
        if (
            not line.strip(" \t")
            or re.match(
                r"^(?: {4}| *\t| {0,3}(?:>|#{1,6}(?:[ \t]|$)|<!--|[-+*] |[0-9]+[.)] ))",
                line,
            )
            or parse_markdown_fence_open(expand_markdown_tabs(line), MARKDOWN_FENCE_CONTEXT)
            is not None
            or policy_html_block_end(line, paragraph_can_continue=True) is not None
            or POLICY_HTML_AMBIGUOUS_START.match(line) is not None
        ):
            next_runs.clear()
    return ends


def policy_html_block_end(line: str, *, paragraph_can_continue: bool) -> re.Pattern[str] | None:
    """Return a non-comment HTML block's end condition, or None for live text.

    Literal tags, processing instructions, declarations and CDATA use explicit
    terminators. Block tags and standalone complete tags end at a blank line.
    Only the standalone complete-tag family cannot interrupt a paragraph.
    """
    if POLICY_HTML_LITERAL_START.match(line):
        return POLICY_HTML_LITERAL_END
    if re.match(r"^ {0,3}<\?", line):
        return re.compile(r"\?>")
    if re.match(r"^ {0,3}<![A-Za-z]", line):
        return re.compile(r">")
    if re.match(r"^ {0,3}<!\[CDATA\[", line):
        return re.compile(r"\]\]>")
    if POLICY_HTML_BLOCK_START.match(line) or (
        not paragraph_can_continue and POLICY_HTML_COMPLETE_TAG.fullmatch(line)
    ):
        return POLICY_HTML_BLANK_END
    return None


@dataclass(frozen=True, slots=True)
class PolicySourceRow:
    """One physical source row with a separate live value and reader mark."""

    line_number: int
    source: str
    value: str | None
    mark: Literal["unsupported", "ambiguous_html"] | None = None
    boundary: Literal["atx", "frontmatter"] | None = None
    kept_columns: tuple[tuple[int, int], ...] | None = None


@dataclass(frozen=True, slots=True)
class PolicySourceOrigin:
    """Half-open original UTF-8 coordinates and effective records for one physical line.

    The first body starts after an optional BOM. Absent kept spans mean the
    row has no eligible projection. An empty tuple records a verified empty one.
    """

    line_number: int
    line_start: int
    body_start: int
    body_end: int
    line_end: int
    records: tuple[PolicySourceRow, ...]
    kept_spans: tuple[tuple[int, int], ...] | None


_LIVE_EMPTY_ROW = 0
_EXCLUDED_EMPTY_ROW = 1
_FRONTMATTER_EMPTY_ROW = 2


class PolicySourceOrigins(Sequence[PolicySourceOrigin]):
    """Retain every physical row and materialize compact empty rows on access."""

    def __init__(
        self,
        line_ends: array[int],
        empty_kinds: bytearray,
        detailed: dict[int, PolicySourceOrigin],
        *,
        has_ambiguous_html: bool = False,
    ) -> None:
        """Keep fixed-width original offsets and detailed records where needed."""
        self._line_ends = line_ends
        self._empty_kinds = empty_kinds
        self._detailed = detailed
        self.has_ambiguous_html = has_ambiguous_html

    def __len__(self) -> int:
        return len(self._line_ends)

    def live_rows(self) -> Iterator[PolicySourceOrigin]:
        """Visit rows with nonempty physical source spans in order."""
        return (row for row in self._detailed.values() if row.kept_spans)

    @staticmethod
    def _empty_record(number: int, kind: int) -> PolicySourceRow:
        return PolicySourceRow(
            number,
            "",
            "" if kind == _LIVE_EMPTY_ROW else None,
            boundary="frontmatter" if kind == _FRONTMATTER_EMPTY_ROW else None,
            kept_columns=() if kind == _LIVE_EMPTY_ROW else None,
        )

    def anchor_records(self) -> Iterator[PolicySourceRow]:
        """Replay the same anchor classifications without rescanning the source."""
        for number, kind in enumerate(self._empty_kinds, 1):
            detailed = self._detailed.get(number)
            if detailed is None:
                yield self._empty_record(number, kind)
            else:
                yield from detailed.records

    @overload
    def __getitem__(self, index: int) -> PolicySourceOrigin: ...

    @overload
    def __getitem__(self, index: slice) -> list[PolicySourceOrigin]: ...

    def __getitem__(self, index: int | slice) -> PolicySourceOrigin | list[PolicySourceOrigin]:
        if isinstance(index, slice):
            return [self[offset] for offset in range(*index.indices(len(self)))]
        if index < 0:
            index += len(self)
        if not 0 <= index < len(self):
            raise IndexError(index)
        number = index + 1
        detailed = self._detailed.get(number)
        if detailed is not None:
            return detailed
        line_start = self._line_ends[index - 1] if index else 0
        kind = self._empty_kinds[index]
        kept: tuple[tuple[int, int], ...] | None = () if kind == _LIVE_EMPTY_ROW else None
        record = self._empty_record(number, kind)
        return PolicySourceOrigin(
            number, line_start, line_start, line_start, self._line_ends[index], (record,), kept
        )


@dataclass(frozen=True, slots=True)
class NativePolicyTableCell:
    """Columns and input bytes from one child of the pinned native table row."""

    start_column: int
    end_column: int
    content: bytes | None


@dataclass(frozen=True, slots=True)
class NativePolicyTextBlock:
    """Positions and retained inline input from a native paragraph or heading."""

    start_line: int
    start_column: int
    end_line: int
    end_column: int
    content: bytes | None
    heading_level: int = 0


@dataclass(frozen=True, slots=True)
class RenderedPolicyPrefix:
    """Verified consumption of a physical prefix and any remaining tab spaces."""

    source_offset: int
    generated_spaces: int = 0


@dataclass(frozen=True, slots=True)
class RenderedPolicySourceSpan:
    """Map a retained byte interval or transformed source-only bytes to one line."""

    line_number: int
    retained_start: int
    retained_end: int
    source_start: int
    source_end: int
    generated_prefix_spaces: int = 0


@dataclass(frozen=True, slots=True)
class RenderedPolicyUnitSource:
    """Verified source evidence for a unit in the same native tree."""

    node_index: int
    spans: tuple[RenderedPolicySourceSpan, ...]
    inline_exclusions: tuple[tuple[int, int], ...] = ()
    footnote_owner: int | None = None
    live_footnote_references: tuple[int, ...] = ()
    authored_html_ranges: tuple[tuple[int, int, int], ...] = ()


def policy_table_interrupts_inline(
    line: str, previous: str, *, allow_single_column: bool = False
) -> bool:
    """Recognize a table separator paired with an apparent source header."""
    if line.startswith(("    ", "\t")) or not previous.strip(" \t"):
        return False
    if not allow_single_column and ("|" not in line or "|" not in previous):
        return False

    def cells(row: str) -> list[str]:
        content = row.strip(" \t").removeprefix("|")
        if content.endswith("|") and not content.endswith("\\|"):
            content = content[:-1]
        return re.split(r"(?<!\\)\|", content)

    delimiters = cells(line)
    return len(delimiters) == len(cells(previous)) and all(
        re.fullmatch(r":?-+:?", cell.strip(" \t")) is not None for cell in delimiters
    )


def policy_inline_block_boundary(line: str, previous: str) -> bool:
    """Recognize source rows that interrupt a plain paragraph's inline markup."""
    return (
        not line.strip(" \t")
        or is_policy_heading(line)
        or starts_policy_list(line)
        or is_policy_thematic_break(line)
        or re.match(r"^ {0,3}(?:>|<!--|=+[ \t]*$|\[\^[^\] \t]+\]:)", line) is not None
        or parse_markdown_fence_open(expand_markdown_tabs(line), MARKDOWN_FENCE_CONTEXT) is not None
        or policy_html_block_end(line, paragraph_can_continue=True) is not None
        or POLICY_HTML_AMBIGUOUS_START.match(line) is not None
        or policy_table_interrupts_inline(line, previous)
    )


def policy_inline_comment_closers(lines: list[str]) -> tuple[list[bool], list[bool]]:
    """Index valid wrapped bodies, including the conservative list-item view."""
    within_paragraph = [False] * len(lines)
    across_list_item = [False] * len(lines)
    paragraph_closes = False
    list_comment_closes = False
    for row in range(len(lines) - 1, -1, -1):
        line = lines[row]
        within_paragraph[row] = paragraph_closes
        across_list_item[row] = list_comment_closes
        dash = line.find("--")
        if dash >= 0:
            # An intervening double dash, including a dash directly before the
            # closing delimiter, invalidates a wrapped body's shared grammar.
            list_comment_closes = line.startswith("-->", dash)
            paragraph_closes = list_comment_closes
        if policy_inline_block_boundary(line, lines[row - 1] if row else ""):
            paragraph_closes = False
    return within_paragraph, across_list_item


def policy_list_interrupts_paragraph(line: str, margin: int) -> bool:
    """Only nonempty bullets and ordered items starting at one interrupt prose."""
    ordered = re.match(r"^ {0,3}([0-9]{1,9})[.)]", line)
    return bool(line[margin:].strip(" ")) and (ordered is None or int(ordered[1]) == 1)


def policy_plain_item_text(leaf: str, *, active: bool, previous: str = "") -> bool:
    """Recognize direct item prose eligible to establish a later sibling."""
    return (
        not leaf.lstrip(" ").startswith(("<", "|"))
        and not policy_table_interrupts_inline(leaf, previous, allow_single_column=True)
        and not consume_blockquote_prefix(leaf)[0]
        and claude_paragraph_text(leaf, paragraph_active=active)
    )


def policy_continued_sibling_margin(line: str, previous: str, margin: int | None) -> int | None:
    """Keep an item's proof across direct or lazy continuation of its paragraph."""
    if margin is None:
        return None
    expanded = expand_markdown_tabs(line)
    indent = " " * margin
    if not expanded.startswith(indent):
        # Only rows inside the item can open a table in its paragraph.
        return margin if policy_plain_item_text(expanded, active=True) else None
    previous = expand_markdown_tabs(previous)
    if previous.startswith(indent) or policy_list_content_indent(previous) == margin:
        previous = previous[margin:]
    return (
        margin
        if policy_plain_item_text(expanded[margin:], active=True, previous=previous)
        else None
    )


def policy_flat_list_paragraph(line: str, margin: int | None, active: bool) -> bool:
    """Recognize a direct paragraph whose enclosing item is already known."""
    expanded = expand_markdown_tabs(line)
    inside = margin is not None and expanded.startswith(" " * margin)
    item_margin = policy_list_content_indent(expanded)
    if item_margin is not None and not inside:
        leaf = expanded[item_margin:]
        active = False
    elif margin is not None and active:
        leaf = expanded[margin:] if inside else expanded
    else:
        return False
    return not consume_blockquote_prefix(leaf)[0] and claude_paragraph_text(
        leaf, paragraph_active=active
    )


def policy_list_opaque_end(leaf: str) -> re.Pattern[str] | MarkdownFence | None:
    """Recognize a possible opaque block inside the established outer margin."""
    html_end = (
        re.compile(r"-->")
        if re.match(r"^ {0,3}<!--", leaf)
        else policy_html_block_end(leaf, paragraph_can_continue=False)
    )
    if html_end is not None:
        return html_end if html_end.search(leaf) is None else None
    fence = parse_markdown_fence_open(leaf, MARKDOWN_FENCE_CONTEXT)
    if fence is not None and not fence.quote_depth and fence.list_content_indent is None:
        return fence
    return None


def policy_list_opaque_closes(leaf: str, end: re.Pattern[str] | MarkdownFence | None) -> bool:
    """Test an opaque delimiter at the same physical margin as its opener."""
    if isinstance(end, MarkdownFence):
        return parse_fence_close_from_content(
            leaf,
            fence_character=end.character,
            minimum_length=end.length,
            allow_arbitrary_indent=end.allow_arbitrary_indent,
        )
    return end is not None and end.search(leaf) is not None


def policy_quoted_opaque_row(
    leaf: str,
    pending: tuple[tuple[ClaudeContainerStep, ...], re.Pattern[str] | MarkdownFence] | None,
    paragraph: bool,
) -> tuple[tuple[tuple[ClaudeContainerStep, ...], re.Pattern[str] | MarkdownFence] | None, bool]:
    """Keep literal rows from proving a lazy paragraph inside an existing quote."""
    if pending is not None:
        steps, end = pending
        content = leaf
        for kind, amount in steps:
            if kind == "quote":
                depth, offset = consume_blockquote_prefix(content, max_depth=amount)
                if depth != amount:
                    break
                content = content[offset:]
            elif content.startswith(" " * amount) or not content.strip(" "):
                content = content[amount:]
            else:
                break
        else:
            return (None if policy_list_opaque_closes(content, end) else pending), True
    if not consume_blockquote_prefix(leaf)[0]:
        return None, False
    steps, offset, overflow = claude_explicit_container(leaf)
    if overflow:
        return None, False
    content = leaf[offset:]
    fence = parse_markdown_fence_open(content, MARKDOWN_FENCE_CONTEXT)
    html_end = (
        re.compile(r"-->")
        if re.match(r"^ {0,3}<!--", content)
        else policy_html_block_end(content, paragraph_can_continue=paragraph)
    )
    opener_end = fence or (
        html_end if html_end is not None and html_end.search(content) is None else None
    )
    return ((steps, opener_end), True) if opener_end is not None else (None, False)


def policy_root_block_interrupts_list(line: str) -> bool:
    """Recognize a shallow block that cannot continue the old item's prose."""
    item_margin = policy_list_content_indent(line)
    if item_margin is not None:
        return policy_list_interrupts_paragraph(line, item_margin)
    return (
        is_policy_heading(line)
        or is_policy_thematic_break(line)
        or consume_blockquote_prefix(line)[0] > 0
        or parse_markdown_fence_open(line, MARKDOWN_FENCE_CONTEXT) is not None
        or policy_html_block_end(line, paragraph_can_continue=True) is not None
    )


def policy_list_comment_margin(
    line: str, previous: str, margin: int | None, paragraph: bool
) -> tuple[int | None, int | None, bool]:
    """Return the physical list margin, leaf offset, and continued container.

    An absent offset means the line belongs to the old item lazily and has
    no explicit leaf prefix to classify.
    """
    if not line.strip(" "):
        # The marker-only row already supplied the item's initial blank.
        # Another blank before any contents ends the empty item.
        if (
            margin is not None
            and not previous[margin:].strip(" ")
            and policy_list_content_indent(previous) == margin
        ):
            return None, 0, False
        return margin, 0, True
    if margin is not None and line.startswith(" " * margin):
        return margin, margin, True
    item_margin = policy_list_content_indent(line)
    if item_margin is not None and (
        margin is not None or not paragraph or policy_list_interrupts_paragraph(line, item_margin)
    ):
        return item_margin, item_margin, False
    if (
        margin is not None
        and paragraph
        and not (
            is_policy_heading(line)
            or is_policy_thematic_break(line)
            or consume_blockquote_prefix(line)[0]
            or parse_markdown_fence_open(line, MARKDOWN_FENCE_CONTEXT) is not None
            or policy_html_block_end(line, paragraph_can_continue=False) is not None
        )
    ):
        return margin, None, True
    return None, 0, margin is None


def policy_list_comment_leaf(
    line: str,
    previous: str,
    margins: tuple[int, ...],
    paragraph: bool,
    quote_margin: int | None,
) -> tuple[tuple[int, ...], int | None, bool]:
    """Locate a physical leaf without relaxing the wrapped comment masking."""
    active: list[int] = []
    offset = 0
    same_path = True
    for depth in range(MAXIMUM_CLAUDE_CONTAINER_STEPS):
        prior = margins[depth] if same_path and depth < len(margins) else None
        leaf = line[offset:]
        # A marker outside an omitted quote belongs to the surrounding
        # container even when its start could not interrupt direct prose.
        direct_paragraph = (
            same_path and paragraph and not (quote_margin == offset and starts_policy_list(leaf))
        )
        margin, relative, same = policy_list_comment_margin(
            leaf, previous[offset:], prior, direct_paragraph
        )
        same_path = same_path and same
        if margin is None:
            return tuple(active), offset, same_path
        active.append(margin)
        if relative is None:
            return (*active, *margins[depth + 1 :]), None, same_path
        offset += margin
    return tuple(active), offset, False


def policy_list_comment_definition_end(
    lines: list[str],
    row: int,
    margin: int,
    spans: dict[int, tuple[int, dict[int, int]]],
) -> int:
    """Reuse reference grammar within the current physical leaf margin."""
    through, ends = spans.get(margin, (-1, {}))
    if row > through:
        span: list[tuple[int, str]] = []
        # A continuation can be indented more than its definition's first
        # row. Cache each span at its owning margin so it is read only once.
        for index in range(row, len(lines)):
            expanded = expand_markdown_tabs(lines[index])
            indent = len(expanded) - len(expanded.lstrip(" "))
            if not expanded.strip(" "):
                break
            # Reference labels and destinations may also continue lazily,
            # without all of the owning item's physical indentation.
            span.append((index, expanded[min(indent, margin) :]))
        ends = markdown_reference_definition_ends([span]) if span else {}
        through = span[-1][0] if span else row
        spans[margin] = through, ends
    return ends.get(row, row - 1)


def read_policy_source(
    text: str, *, anchor_view: bool = False, capture_origins: bool = False
) -> list[PolicySourceRow]:
    """Return policy records in physical order, including repeated marks."""
    return list(iter_policy_source(text, anchor_view=anchor_view, capture_origins=capture_origins))


def iter_policy_source(
    text: str,
    *,
    anchor_view: bool = False,
    capture_origins: bool = False,
    authoring_metadata: bool = False,
    rendered_header_lines: int = 0,
) -> Iterator[PolicySourceRow]:
    """Classify policy block and inline state without inferring marks from prose.

    Section checks retain their diagnostic and paragraph-normalization input.
    Required anchors use physical margins and live text around closed comments.
    Authoring metadata is opt-in for required content and its rendered evidence.
    """
    if capture_origins and not anchor_view:
        raise ValueError("Policy source origins require the anchor view.")
    original_lines = markdown_lines(text.removeprefix("\ufeff") if anchor_view else text)
    if not 0 <= rendered_header_lines <= len(original_lines):
        raise InstructionContractValidationError("Invalid rendered metadata row range.")
    frontmatter_end = rendered_header_lines or leading_policy_frontmatter_end(original_lines)
    projected_header_lines = rendered_header_lines
    if authoring_metadata and not frontmatter_end:
        projected_header_lines, _ = authoring_frontmatter_boundary(
            support.iter_markdown_lines(text.removeprefix("\ufeff"))
        )
        frontmatter_end = projected_header_lines
    if projected_header_lines:
        # Supplemental scans share the projected prefix. Evidence keeps the original rows.
        lines = [""] * frontmatter_end + original_lines[frontmatter_end:]
        physical = lines
    else:
        lines = original_lines
        # The anchor view and the supplemental scan each consume their own BOM.
        physical = markdown_lines(text) if anchor_view and text.startswith("\ufeff") else lines
    allow_ordered = markdown_ordered_fence_guard(
        physical, markdown_document=not projected_header_lines
    )
    footnote_outer: dict[int, tuple[support.FenceContainer, ...]] = {}
    footnote_prose: dict[int, support.FootnoteProse] = {}
    footnotes = set(
        footnote_fence_rows(
            physical,
            markdown_document=True,
            outer_opening_containers=footnote_outer,
            post_fence_prose=footnote_prose,
        )
    )
    span_ends = policy_code_span_ends(lines, footnotes) if "`" in text else {}
    inline_closers, list_comment_closers = (
        policy_inline_comment_closers(lines) if anchor_view and "<!--" in text else ([], [])
    )
    backtick_run = re.compile(r"`+")

    def emit(
        row: int,
        value: str | None = None,
        *,
        mark: Literal["unsupported", "ambiguous_html"] | None = None,
        boundary: Literal["atx", "frontmatter"] | None = None,
        kept_columns: tuple[tuple[int, int], ...] | None = None,
    ) -> PolicySourceRow:
        return PolicySourceRow(row + 1, original_lines[row], value, mark, boundary, kept_columns)

    quoted_paragraph_can_continue = False
    quoted_paragraph_depth = 0
    unsupported_quote = False
    paragraph_can_continue = False
    list_content_indent: int | None = None
    comment_kind: Literal["block", "inline", "list-inline"] | None = None
    active_fence: MarkdownFence | None = None
    active_html_end: re.Pattern[str] | None = None
    fence_outer_margin = html_outer_margin = 0
    nested_comment_leaf = False
    comment_list_margins: tuple[int, ...] = ()
    tracked_list_comment = False
    uncertain_comment_block = False
    flat_list_paragraph = False
    confirmed_list_margin: int | None = None
    confirmed_quote_paragraph = False
    quoted_opaque: (
        tuple[tuple[ClaudeContainerStep, ...], re.Pattern[str] | MarkdownFence] | None
    ) = None
    confirmed_empty_item = False
    sibling_paragraph_margin: int | None = None
    restart_after_item_blank = False
    after_owned_fence = False
    previous_sibling_blank = False
    after_item_heading = False
    after_physical_plain = False
    flat_outer = False
    certain_shadow = False
    sibling_shadow = False
    previous_sibling_fence_close = False
    preceding_literal_close = False
    list_opaque_end: re.Pattern[str] | MarkdownFence | None = None
    comment_quote_margin: int | None = None
    comment_quote_depth = 0
    comment_quote_contains_item = False
    comment_reference_only = False
    comment_definition_end = -1
    comment_definition_spans: dict[int, tuple[int, dict[int, int]]] = {}
    code_end: tuple[int, int] | None = None
    for row, line in enumerate(lines):
        if row < frontmatter_end:
            yield emit(row, boundary="frontmatter")
            continue
        after_literal, preceding_literal_close = preceding_literal_close, False
        after_fence, after_owned_fence = after_owned_fence, False
        after_sibling_fence, previous_sibling_fence_close = previous_sibling_fence_close, False
        after_heading, after_item_heading = after_item_heading, False
        after_plain, after_physical_plain = after_physical_plain, False
        list_opaque_on_row = list_opaque_end is not None
        certain_on_row = False
        # A lazy prose row can outdent a list item without ending its
        # paragraph. Keep that proof for the next sibling marker only.
        prior_sibling_margin = sibling_paragraph_margin
        after_sibling_blank = previous_sibling_blank
        previous_sibling_blank = (
            prior_sibling_margin is not None
            and prior_sibling_margin == confirmed_list_margin
            and not line.strip(" \t")
        )
        sibling_paragraph_margin = policy_continued_sibling_margin(
            line, lines[row - 1] if row else "", prior_sibling_margin
        )
        prior_list_margin = confirmed_list_margin
        if confirmed_list_margin is not None:
            expanded = expand_markdown_tabs(line)
            blank = not expanded.strip(" ")
            inside = expanded.startswith(" " * confirmed_list_margin)
            from_direct_block = confirmed_empty_item or after_sibling_fence or after_sibling_blank
            if (
                sibling_paragraph_margin is None
                and inside
                and flat_outer
                and (
                    from_direct_block
                    or restart_after_item_blank
                    and row > 0
                    and not lines[row - 1].strip(" \t")
                )
                and list_opaque_end is None
                and quoted_opaque is None
                and active_fence is None
                and active_html_end is None
                and comment_kind is None
                and code_end is None
            ):
                plain_leaf = expanded[confirmed_list_margin:]
                if not plain_leaf.startswith(" ") and policy_plain_item_text(
                    plain_leaf, active=False
                ):
                    sibling_paragraph_margin = confirmed_list_margin
            lazy_quote = (
                not inside
                and flat_outer
                and confirmed_quote_paragraph
                and code_end is None
                and active_fence is None
                and active_html_end is None
                and comment_kind is None
                and not consume_blockquote_prefix(expanded)[0]
                and claude_paragraph_text(expanded, paragraph_active=True)
            )
            if not inside and (blank and confirmed_empty_item or not blank and not lazy_quote):
                # The marker itself supplies the first blank of an empty item.
                # A blank that reaches its content margin can still belong
                # to the item. A definite dedent drops ownership.
                if certain_shadow or after_literal:
                    list_content_indent = None
                    paragraph_can_continue = False
                confirmed_list_margin = None
                quoted_opaque = None
                confirmed_empty_item = False
                list_opaque_end = None
                certain_shadow = False
                sibling_shadow = False
            elif not blank:
                confirmed_empty_item = False
            prior_quote_paragraph = confirmed_quote_paragraph
            if not lazy_quote:
                confirmed_quote_paragraph = False
            carried_quoted_opaque = quoted_opaque is not None
            quoted_literal = False
            if confirmed_list_margin is not None and carried_quoted_opaque:
                quoted_opaque, quoted_literal = policy_quoted_opaque_row(
                    expanded[confirmed_list_margin:],
                    quoted_opaque,
                    prior_quote_paragraph,
                )
            if (
                confirmed_list_margin is not None
                and not lazy_quote
                and code_end is None
                and active_fence is None
                and active_html_end is None
            ):
                outer_leaf = expanded[confirmed_list_margin:]
                _, seen_offset = consume_blockquote_prefix(outer_leaf)
                # A child item can retain a lazy paragraph on rows at the
                # outer margin. Those rows cannot prove a direct outer leaf.
                if inside and starts_policy_list(outer_leaf[seen_offset:]):
                    flat_outer = False
                # Indented opaque blocks can own an apparent inline opener and
                # fence even when the ordinary reader marks their rows unsupported.
                if list_opaque_end is None and comment_kind is None:
                    list_opaque_end = policy_list_opaque_end(outer_leaf)
                    # Keep separate proof for direct prose after this fence.
                    # A preceding blank, empty item or close qualifies only
                    # for a physically direct opening without a carried quote.
                    sibling_shadow = (
                        flat_outer
                        and isinstance(list_opaque_end, MarkdownFence)
                        and (
                            prior_sibling_margin == confirmed_list_margin
                            or from_direct_block
                            and inside
                            and not outer_leaf.startswith(" ")
                            and not carried_quoted_opaque
                        )
                    )
                    certain_shadow = bool(
                        (
                            after_fence
                            or flat_outer
                            and after_heading
                            or flat_outer
                            and (after_plain or prior_quote_paragraph)
                            and len(expanded) - len(expanded.lstrip(" ")) >= 4
                        )
                        and isinstance(list_opaque_end, MarkdownFence)
                    )
                elif policy_list_opaque_closes(outer_leaf, list_opaque_end):
                    preceding_literal_close = certain_shadow
                    previous_sibling_fence_close, sibling_shadow = sibling_shadow, False
                    after_owned_fence, certain_shadow = certain_shadow, False
                    list_opaque_end = None
                elif certain_shadow:
                    certain_on_row = True
                after_item_heading = (
                    not list_opaque_on_row
                    and list_opaque_end is None
                    and comment_kind is None
                    and is_policy_heading(outer_leaf)
                )
                after_physical_plain = (
                    not list_opaque_on_row
                    and not outer_leaf.startswith(" ")
                    and list_opaque_end is None
                    and comment_kind is None
                    and not consume_blockquote_prefix(outer_leaf)[0]
                    and claude_paragraph_text(outer_leaf)
                )
                if not carried_quoted_opaque:
                    quoted_opaque, quoted_literal = policy_quoted_opaque_row(
                        outer_leaf, None, prior_quote_paragraph
                    )
                quote_depth, quote_offset = consume_blockquote_prefix(outer_leaf)
                confirmed_quote_paragraph = (
                    bool(quote_depth)
                    and not quoted_literal
                    and comment_kind is None
                    and not list_opaque_on_row
                    and list_opaque_end is None
                    and claude_paragraph_text(outer_leaf[quote_offset:])
                )
        continued_comment = comment_kind is not None
        if active_html_end is not None and html_outer_margin:
            expanded = expand_markdown_tabs(line)
            if expanded.strip(" ") and not expanded.startswith(" " * html_outer_margin):
                active_html_end = None
        if active_html_end is not None:
            if comment_kind == "list-inline" and "-->" in line:
                comment_kind = None
            if active_html_end is POLICY_HTML_LITERAL_END and POLICY_HTML_TEXTAREA_END.search(line):
                yield emit(row, POLICY_HTML_AMBIGUITY_PREFIX + line, mark="ambiguous_html")
            if active_html_end.search(line):
                active_html_end = None
            yield emit(row)
            continue
        expanded = expand_markdown_tabs(line)
        left_proven_list_fence = False
        if active_fence is not None:
            contained = (
                not fence_outer_margin
                or expanded.startswith(" " * fence_outer_margin)
                or not expanded.strip(" ")
            )
            content = (
                active_fence_content(expanded[fence_outer_margin:], active_fence)
                if contained
                else None
            )
            if content is not None:
                if comment_kind == "list-inline" and "-->" in line:
                    comment_kind = None
                if parse_fence_close_from_content(
                    content,
                    fence_character=active_fence.character,
                    minimum_length=active_fence.length,
                    allow_arbitrary_indent=active_fence.allow_arbitrary_indent,
                    source_line=line,
                ):
                    after_owned_fence = bool(
                        confirmed_list_margin is not None
                        and (
                            fence_outer_margin == confirmed_list_margin
                            or not active_fence.quote_depth
                            and active_fence.list_content_indent == confirmed_list_margin
                        )
                    )
                    # The general fence may come from a masked list comment.
                    # A genuine marker-line close separately proves its item.
                    previous_sibling_fence_close = (
                        confirmed_list_margin is not None
                        and active_fence.list_content_indent == confirmed_list_margin
                        and not active_fence.quote_depth
                        and flat_outer
                        and comment_kind is None
                    )
                    active_fence = None
                yield emit(row)
                continue
            active_fence = None
            left_proven_list_fence = bool(fence_outer_margin and not tracked_list_comment)
            if left_proven_list_fence:
                # This bare fallback fence was owned by the outer item. Its
                # dedent leaves that item even while comment masking continues.
                list_content_indent = None
                paragraph_can_continue = False
                uncertain_comment_block = False
        if anchor_view:
            flat_list_paragraph = (
                comment_kind is None
                and code_end is None
                and policy_flat_list_paragraph(line, list_content_indent, flat_list_paragraph)
            )
        if (
            comment_kind == "list-inline"
            and not tracked_list_comment
            and (
                left_proven_list_fence
                or (
                    row > 0
                    and line.strip(" \t")
                    and not line.lstrip(" ").startswith("\t")
                    and len(line) - len(line.lstrip(" ")) < 2
                    and (
                        not lines[row - 1].strip(" \t")
                        or not uncertain_comment_block
                        and policy_root_block_interrupts_list(line)
                    )
                )
            )
        ):
            # A proven fence owning the outer item must end on a real
            # dedent. With unknown ancestry, at fewer than two columns a
            # definite block or real blank still ends the old item.
            tracked_list_comment = True
            comment_list_margins = ()
            nested_comment_leaf = False
            comment_quote_margin = None
            comment_reference_only = False
            comment_definition_end = -1
            paragraph_can_continue = False
        if comment_kind == "list-inline" and tracked_list_comment:
            expanded = expand_markdown_tabs(line)
            raw_html_ambiguity = POLICY_HTML_AMBIGUOUS_START.match(line)
            if raw_html_ambiguity:
                yield emit(row, POLICY_HTML_AMBIGUITY_PREFIX + line, mark="ambiguous_html")
            previous = expand_markdown_tabs(lines[row - 1]) if row else ""
            old_outer = comment_list_margins[0] if comment_list_margins else None
            comment_list_margins, offset, in_old_container = policy_list_comment_leaf(
                expanded,
                previous,
                comment_list_margins,
                paragraph_can_continue,
                comment_quote_margin,
            )
            list_content_indent = comment_list_margins[0] if comment_list_margins else None
            if list_content_indent != old_outer:
                nested_comment_leaf = False
            continuing = in_old_container and paragraph_can_continue
            if offset is not None:
                comment_leaf = expanded[offset:]
                if not raw_html_ambiguity and POLICY_HTML_AMBIGUOUS_START.match(comment_leaf):
                    yield emit(row, POLICY_HTML_AMBIGUITY_PREFIX + line, mark="ambiguous_html")
                html_end = policy_html_block_end(
                    comment_leaf,
                    paragraph_can_continue=continuing and comment_quote_margin != offset,
                )
                if html_end is not None:
                    if html_end is POLICY_HTML_LITERAL_END and POLICY_HTML_TEXTAREA_END.search(
                        comment_leaf
                    ):
                        yield emit(
                            row,
                            POLICY_HTML_AMBIGUITY_PREFIX + line,
                            mark="ambiguous_html",
                        )
                    active_html_end = None if html_end.search(comment_leaf) else html_end
                    html_outer_margin = offset
                    comment_quote_margin = None
                    comment_reference_only = False
                    paragraph_can_continue = False
                    close = line.find("-->")
                    if close >= 0:
                        comment_kind = None
                        if line[close + 3 :].strip(" \t"):
                            yield emit(
                                row,
                                "[unsupported comment tail] " + line,
                                mark="unsupported",
                            )
                            continue
                    yield emit(row)
                    continue
                active_fence = parse_markdown_fence_open(comment_leaf, MARKDOWN_FENCE_CONTEXT)
                if active_fence is not None:
                    fence_outer_margin = offset
                    comment_quote_margin = None
                    comment_reference_only = False
                    paragraph_can_continue = False
                    if "-->" in line:
                        comment_kind = None
                    yield emit(row)
                    continue
                same_quote_margin = comment_quote_margin == offset
                quote_depth, quote_offset = consume_blockquote_prefix(comment_leaf)
                quoted = bool(quote_depth)
                if quoted:
                    same_quote_leaf = (
                        same_quote_margin
                        and comment_quote_depth == quote_depth
                        and not comment_quote_contains_item
                    )
                    quote_continues = (
                        quoted_policy_paragraph(comment_leaf, same_quote_leaf) is not False
                    )
                    comment_quote_depth = (
                        max(comment_quote_depth, quote_depth) if same_quote_margin else quote_depth
                    )
                    comment_quote_contains_item = starts_policy_list(
                        comment_leaf[quote_offset:]
                    ) or (same_quote_margin and comment_quote_contains_item)
                else:
                    quote_continues = (
                        same_quote_margin
                        and bool(comment_leaf.strip(" "))
                        and not (
                            is_policy_heading(comment_leaf)
                            or is_policy_thematic_break(comment_leaf)
                            or starts_policy_list(comment_leaf)
                        )
                    )
                comment_quote_margin = offset if quote_continues else None
                leaf_item_margin = policy_list_content_indent(comment_leaf)
                starts_nested_item = leaf_item_margin is not None and (
                    not continuing
                    or policy_list_interrupts_paragraph(comment_leaf, leaf_item_margin)
                )
                nested_comment_leaf = nested_comment_leaf or (offset > 0 and starts_nested_item)
                block = (
                    is_policy_heading(comment_leaf)
                    or is_policy_thematic_break(comment_leaf)
                    or (not offset and quoted)
                    or (
                        starts_nested_item
                        and leaf_item_margin is not None
                        and not comment_leaf[leaf_item_margin:].strip(" ")
                    )
                    or (
                        not nested_comment_leaf
                        and (
                            continuing
                            and not comment_reference_only
                            and re.fullmatch(r" {0,3}(?:=+|-+)[ \t]*", comment_leaf)
                            or not continuing
                            and comment_leaf.startswith("    ")
                        )
                    )
                )
                # A plain-looking omitted quote prefix can continue the
                # quote's paragraph, without opening a paragraph at root.
                paragraph_can_continue = (
                    offset > 0 and quote_continues
                    if quoted or quote_continues
                    else bool(comment_leaf.strip(" ") and not block)
                )
                # A definition-only prefix is removed before a setext
                # underline can form a heading from ordinary paragraph text.
                reference_start = (not continuing or comment_reference_only) and re.match(
                    r"^ {0,3}\[", comment_leaf
                ) is not None
                if reference_start:
                    comment_definition_end = policy_list_comment_definition_end(
                        lines, row, offset, comment_definition_spans
                    )
                # An uncertain quoted continuation may be part of a definition
                # outside the qualified margin. Do not infer a setext paragraph.
                comment_reference_only = row <= comment_definition_end or (
                    comment_reference_only and comment_leaf.lstrip(" ").startswith(('"', "'", "("))
                )
        elif comment_kind == "list-inline":
            # Real code or HTML can begin after the source leaves the list
            # while the anchor view still hides its wrapped comment.
            previous = lines[row - 1] if row else ""
            before_previous = lines[row - 2] if row > 1 else ""
            # A fence or HTML block with unresolved ancestry may still
            # own a later row even if its absolute-margin scan has ended.
            uncertain_comment_block = uncertain_comment_block or (
                policy_html_block_end(line, paragraph_can_continue=False) is not None
            )
            if POLICY_HTML_AMBIGUOUS_START.match(line):
                yield emit(row, POLICY_HTML_AMBIGUITY_PREFIX + line, mark="ambiguous_html")
            html_end = policy_html_block_end(
                line,
                paragraph_can_continue=not policy_inline_block_boundary(previous, before_previous),
            )
            if html_end is not None:
                if html_end is POLICY_HTML_LITERAL_END and POLICY_HTML_TEXTAREA_END.search(line):
                    yield emit(row, POLICY_HTML_AMBIGUITY_PREFIX + line, mark="ambiguous_html")
                active_html_end = None if html_end.search(line) else html_end
                html_outer_margin = 0
                close = line.find("-->")
                if close >= 0:
                    comment_kind = None
                    if line[close + 3 :].strip(" \t"):
                        yield emit(row, "[unsupported comment tail] " + line, mark="unsupported")
                        continue
                yield emit(row)
                continue
            active_fence = parse_markdown_fence_open(expanded, MARKDOWN_FENCE_CONTEXT)
            if active_fence is not None:
                # A bare fence at up to three spaces cannot be two list items
                # deep or lazily continue a quote. A continuously qualified
                # outer item is enough to establish which dedent ends it.
                fence_outer_margin = (
                    confirmed_list_margin
                    if confirmed_list_margin is not None
                    and confirmed_list_margin == list_content_indent
                    and not active_fence.quote_depth
                    and active_fence.list_content_indent is None
                    and not list_opaque_on_row
                    and list_opaque_end is None
                    and not uncertain_comment_block
                    else 0
                )
                uncertain_comment_block = not fence_outer_margin
                if "-->" in line:
                    comment_kind = None
                yield emit(row)
                continue
        if comment_kind is None and code_end is None:
            if row in footnotes:
                if (outer := footnote_outer.get(row)) is not None:
                    list_content_indent = outer[0][1] if outer and outer[0][0] == "list" else None
                yield emit(row)
                paragraph_can_continue = False
                quoted_paragraph_can_continue = False
                continue
            if POLICY_HTML_AMBIGUOUS_START.match(line):
                # These starts differ between CommonMark 0.31.2 and GFM 0.29.
                # Keep document-level uncertainty visible even outside a section.
                yield emit(row, POLICY_HTML_AMBIGUITY_PREFIX + line, mark="ambiguous_html")
            if row in footnote_prose:
                yield emit(row, "[unsupported indented policy] " + line, mark="unsupported")
                continue
            if not line:
                # Let block ownership consume the blank before skipping inline work.
                paragraph_can_continue = quoted_paragraph_can_continue = unsupported_quote = False
                yield emit(row, "", kept_columns=() if capture_origins else None)
                continue
            indent = len(expanded) - len(expanded.lstrip(" "))
            quote_depth, quote_offset = consume_blockquote_prefix(expanded)
            quote_content = expanded[quote_offset:]
            if (
                quoted_paragraph_can_continue
                and max(quoted_paragraph_depth, quote_depth) > 1
                and quote_depth != quoted_paragraph_depth
                and quote_content.strip(" ")
                and len(quote_content) - len(quote_content.lstrip(" ")) >= 4
            ):
                # Omitted or changed nested containers can expose an indented
                # block and later live text. Do not guess paragraph laziness.
                unsupported_quote = True
                quoted_paragraph_can_continue = False
                yield emit(row, "[unsupported quoted policy] " + line, mark="unsupported")
                continue
            html_end = policy_html_block_end(
                line,
                paragraph_can_continue=(paragraph_can_continue or quoted_paragraph_can_continue),
            )
            ordered = re.match(r"^ {0,3}([0-9]{1,9})[.)](?:[ \t]|$)", line)
            if (
                paragraph_can_continue
                and list_content_indent is None
                and ordered is not None
                and int(ordered.group(1)) != 1
            ):
                # A non-1 start cannot interrupt a direct paragraph. Do not
                # let a stateless fence parser hide this live continuation.
                yield emit(row, "[unsupported ordered continuation] " + line, mark="unsupported")
                continue
            outside_block = (
                is_policy_heading(line)
                or starts_policy_list(line)
                or is_policy_thematic_break(line)
                or consume_blockquote_prefix(line)[0] > 0
                or re.match(r"^ {0,3}<!--", line) is not None
                or html_end is not None
                or parse_markdown_fence_open(expanded, MARKDOWN_FENCE_CONTEXT) is not None
            )
            if line.strip(" \t") and list_content_indent is not None:
                if indent >= list_content_indent and (
                    indent >= 4
                    or is_policy_heading(line)
                    or consume_blockquote_prefix(line)[0]
                    or re.match(r"^ {0,3}<!--", line)
                    or html_end is not None
                    or parse_markdown_fence_open(expanded, MARKDOWN_FENCE_CONTEXT) is not None
                ):
                    yield emit(row, "[unsupported nested policy] " + line, mark="unsupported")
                    continue
                if indent < list_content_indent and (not paragraph_can_continue or outside_block):
                    list_content_indent = None
            sibling_outdent = prior_sibling_margin is not None and indent < prior_sibling_margin
            can_start_shallow_item = (
                not paragraph_can_continue or prior_list_margin is not None or sibling_outdent
            )
            if not line.strip(" \t") or outside_block:
                paragraph_can_continue = False
            if not line.strip(" \t") or is_policy_heading(line):
                quoted_paragraph_can_continue = False
                unsupported_quote = False
            if html_end is not None:
                # An unquoted interrupting block ends the preceding quote;
                # its contents must not become live at a later heading.
                quoted_paragraph_can_continue = False
                unsupported_quote = False
            if unsupported_quote:
                # Preserve the entire ambiguous region in the failure identity;
                # none of its lines can masquerade as a required live clause.
                yield emit(row, "[unsupported quoted policy] " + line, mark="unsupported")
                continue
            if not consume_blockquote_prefix(line)[0]:
                item_indent = policy_list_content_indent(line)
                if item_indent is not None and (
                    list_content_indent is None or indent < list_content_indent
                ):
                    list_content_indent = item_indent
                    item_leaf = expanded[item_indent:]
                    if (
                        anchor_view
                        and indent < 2
                        and (
                            item_leaf.strip(" ")
                            or row == frontmatter_end
                            or not lines[row - 1].strip(" \t")
                            or prior_list_margin is not None
                            or sibling_outdent
                        )
                        and (
                            can_start_shallow_item
                            or policy_list_interrupts_paragraph(expanded, item_indent)
                        )
                    ):
                        confirmed_list_margin = item_indent
                        sibling_paragraph_margin = (
                            item_indent if policy_plain_item_text(item_leaf, active=False) else None
                        )
                        # Preserve the existing eligibility after a late
                        # blank. Mid-line punctuation only proves the direct
                        # paragraph and blanks immediately following it.
                        restart_after_item_blank = (
                            sibling_paragraph_margin is not None
                            and "<" not in item_leaf
                            and "|" not in item_leaf
                        ) or not item_leaf.strip(" ")
                        flat_outer = not (
                            starts_policy_list(item_leaf[consume_blockquote_prefix(item_leaf)[1] :])
                        )
                        confirmed_empty_item = not item_leaf.strip(" ")
                        list_opaque_end = policy_list_opaque_end(item_leaf)
                        quoted_opaque, _ = policy_quoted_opaque_row(item_leaf, None, False)
                        confirmed_quote_paragraph = False
                if re.match(r"^ {0,3}(?:[-+*]|[0-9]{1,9}[.)]) {5,}[^ ]", expanded):
                    # More than four visual padding columns begin item code.
                    # Preserve its source instead of normalizing it into policy.
                    paragraph_can_continue = False
                    quoted_paragraph_can_continue = False
                    quoted_paragraph_depth = 0
                    yield emit(row, "[unsupported list code] " + line, mark="unsupported")
                    continue
            active_fence = parse_markdown_fence_open(
                expanded, MARKDOWN_FENCE_CONTEXT, row=row, allow_ordered=allow_ordered
            )
            if active_fence is not None:
                fence_outer_margin = 0
                if (
                    confirmed_list_margin is not None
                    and active_fence.list_content_indent == confirmed_list_margin
                    and not active_fence.quote_depth
                    and isinstance(list_opaque_end, MarkdownFence)
                    and (list_opaque_end.character, list_opaque_end.length)
                    == (active_fence.character, active_fence.length)
                ):
                    # The normal reader owns this exact marker-line fence.
                    # Its shadow must not survive a close observed there.
                    list_opaque_end = None
                quoted_paragraph_can_continue = False
                yield emit(row)
                continue
            if consume_blockquote_prefix(line)[0]:
                if not quoted_paragraph_can_continue:
                    quoted_paragraph_depth = 0
                leaf = quoted_policy_paragraph(
                    line,
                    quoted_paragraph_can_continue and quote_depth <= quoted_paragraph_depth,
                )
                unsupported_quote = leaf is None
                quoted_paragraph_can_continue = leaf is True
                if quoted_paragraph_can_continue:
                    quoted_paragraph_depth = max(quoted_paragraph_depth, quote_depth)
                else:
                    quoted_paragraph_depth = 0
                if unsupported_quote:
                    yield emit(row, "[unsupported quoted policy] " + line, mark="unsupported")
                else:
                    yield emit(row)
                continue
            if quoted_paragraph_can_continue:
                if (
                    starts_policy_list(line)
                    or is_policy_thematic_break(line)
                    or re.match(r"^ {0,3}<!--", line)
                ):
                    quoted_paragraph_can_continue = False
                elif re.match(r"^ {0,3}<", line) or "|" in line:
                    unsupported_quote = True
                    quoted_paragraph_can_continue = False
                    yield emit(row, "[unsupported quoted policy] " + line, mark="unsupported")
                    continue
                else:
                    yield emit(row)
                    continue
            if re.match(r"^(?: {4}| *\t)", line):
                if paragraph_can_continue:
                    yield emit(row, "[unsupported indented policy] " + line, mark="unsupported")
                else:
                    yield emit(row)
                continue
            if html_end is not None:
                # A block start wins over inline delimiters on this whole line.
                if html_end is POLICY_HTML_LITERAL_END and POLICY_HTML_TEXTAREA_END.search(line):
                    yield emit(row, POLICY_HTML_AMBIGUITY_PREFIX + line, mark="ambiguous_html")
                active_html_end = None if html_end.search(line) else html_end
                html_outer_margin = 0
                paragraph_can_continue = False
                quoted_paragraph_can_continue = False
                list_content_indent = None
                yield emit(row)
                continue
        # Keep an ATX block break even when its own inline text is unsupported.
        # A heading-like line in an open comment or code span is still content.
        boundary: Literal["atx"] | None = (
            "atx" if comment_kind is None and code_end is None and is_policy_heading(line) else None
        )
        visible: list[str] = []
        kept_columns: list[tuple[int, int]] | None = [] if capture_origins else None
        run_start = 0 if comment_kind is None else None
        elided_comment = comment_kind is not None
        row_marked = False
        column = 0
        while column < len(line):
            if code_end is not None:
                if row < code_end[0]:
                    visible.append(line[column:])
                    break
                visible.append(line[column : code_end[1]])
                column = code_end[1]
                code_end = None
            elif comment_kind is not None:
                end = line.find("-->", column)
                if end == -1:
                    break
                column = end + 3
                run_start = column
                block_tail = comment_kind == "block"
                comment_kind = None
                if line[column:].strip(" \t") and (
                    block_tail
                    or not anchor_view
                    or policy_inline_block_boundary(line, lines[row - 1] if row else "")
                ):
                    visible.append("[unsupported comment tail] " + line)
                    row_marked = True
                    break
            elif line[column] == "\\" and column + 1 < len(line):
                # Escaped delimiters are literal, including escaped backticks.
                visible.append(line[column : column + 2])
                column += 2
            elif line[column] == "`":
                run = backtick_run.match(line, column)
                assert run is not None
                width = len(run.group())
                code_end = span_ends.get((row, column))
                if code_end is None:
                    visible.append(run.group())
                    column += width
            elif certain_on_row and line.startswith("<!--", column):
                row_marked = True
                visible.append("<!--")
                column += 4
            elif line.startswith("<!--", column):
                end = line.find("-->", column + 2)
                block_comment = column <= 3 and not line[:column].strip(" ")
                wrapped_comment = (
                    end == -1
                    and anchor_view
                    and boundary is None
                    and line.find("--", column + 4) == -1
                    and (
                        inline_closers[row]
                        or (list_content_indent is not None and list_comment_closers[row])
                    )
                )
                if end == -1 and not block_comment and not wrapped_comment:
                    # Unmatched inline markup stays unsupported without hiding
                    # later blocks. In the anchor view, the explicit list
                    # policy also keeps a complete comment hidden across dedent.
                    visible.append("[unsupported inline comment] " + line[column:])
                    row_marked = True
                    break
                comment_content = line[column + 4 : end]
                ambiguous_inline = end < column + 4 or (
                    comment_content.startswith((">", "->"))
                    or comment_content.endswith("-")
                    or "--" in comment_content
                )
                if end != -1 and not block_comment and ambiguous_inline:
                    # Use the shared CommonMark/GFM grammar. Renderer-specific
                    # inline forms must not hide a potentially visible clause.
                    visible.append("[unsupported inline comment] " + line[column:])
                    row_marked = True
                    break
                if block_comment and end != -1 and line[end + 3 :].strip(" \t"):
                    visible.append("[unsupported comment tail] " + line)
                    row_marked = True
                    break
                elided_comment = True
                if kept_columns is not None and run_start is not None and run_start < column:
                    kept_columns.append((run_start, column))
                run_start = None if end == -1 else end + 3
                if not block_comment and end != -1:
                    # A comment is an inline token boundary, not removable
                    # source text. Keep it before paragraph normalization so
                    # deleting it cannot synthesize links or other markup.
                    if not anchor_view:
                        visible.append(line[column : end + 3])
                    column = end + 3
                    continue
                if end == -1:
                    if block_comment:
                        comment_kind = "block"
                    elif anchor_view and list_content_indent is not None:
                        expanded_opener = expand_markdown_tabs(line)
                        uncertain_comment_block = False
                        # Track an explicit item or an established flat paragraph.
                        # Other inherited rows may omit unknown container prefixes.
                        explicit_item = (
                            policy_list_content_indent(expanded_opener) == list_content_indent
                        )
                        tracked_list_comment = explicit_item or flat_list_paragraph
                        comment_kind = (
                            "list-inline"
                            if tracked_list_comment or not inline_closers[row]
                            else "inline"
                        )
                        if tracked_list_comment:
                            assert list_content_indent is not None
                            steps, _offset, overflows = (
                                claude_explicit_container(expanded_opener)
                                if explicit_item
                                else ((), 0, False)
                            )
                            margins: list[int] = []
                            for kind, margin in steps:
                                if kind != "list":
                                    break
                                margins.append(margin)
                            comment_list_margins = tuple(margins) or (list_content_indent,)
                            nested_comment_leaf = overflows or len(steps) > len(margins)
                            quote_leaf = expanded_opener[sum(margins) :] if explicit_item else ""
                            comment_quote_depth, quote_offset = consume_blockquote_prefix(
                                quote_leaf
                            )
                            comment_quote_contains_item = starts_policy_list(
                                quote_leaf[quote_offset:]
                            )
                            comment_quote_margin = (
                                sum(margins)
                                if comment_quote_depth
                                and quoted_policy_paragraph(quote_leaf, False) is not False
                                else None
                            )
                            comment_reference_only = False
                            comment_definition_end = -1
                    else:
                        comment_kind = "inline"
                    column += 4
                else:
                    column = end + 3
            else:
                visible.append(line[column])
                column += 1
        live_source = "".join(visible)
        observed = live_source.strip(" \t")
        trailing_spaces = len(line) - len(line.rstrip(" "))
        if (
            observed
            and trailing_spaces >= 2
            and code_end is None
            and comment_kind is None
            and not is_policy_heading(line)
            and not observed.startswith("|")
        ):
            # Keep physical endings until the paragraph parser can distinguish
            # a hard break from harmless block-final padding.
            observed += " " * trailing_spaces
        if elided_comment and (
            (is_policy_heading(observed) and not is_policy_heading(line))
            or (starts_policy_list(observed) and not starts_policy_list(line))
            or observed.startswith("|")
        ):
            observed = "[unsupported comment structure] " + line
            row_marked = True
        if row_marked:
            yield emit(row, observed, mark="unsupported", boundary=boundary)
        else:
            if kept_columns is not None and run_start is not None and run_start < len(line):
                kept_columns.append((run_start, len(line)))
            yield emit(
                row,
                live_source if anchor_view else observed,
                boundary=boundary,
                kept_columns=None if kept_columns is None else tuple(kept_columns),
            )
        if observed:
            paragraph_can_continue = not (
                is_policy_heading(line)
                or is_policy_thematic_break(line)
                or observed.startswith("|")
                or re.match(r"^ {0,3}<!--", line)
                or re.fullmatch(r"(?:[-+*]|[0-9]{1,9}[.)])[ \t]*", observed)
            )
        elif not continued_comment and comment_kind is None:
            paragraph_can_continue = False


def read_policy_source_origins(text: str, *, excluded_header_lines: int = 0) -> PolicySourceOrigins:
    """Join the original policy spans and suppress any projected metadata rows."""
    records = iter_policy_source(
        text,
        anchor_view=True,
        capture_origins=True,
        authoring_metadata=True,
        rendered_header_lines=excluded_header_lines,
    )
    next_record = next(records, None)
    line_ends: array[int] = array("Q")
    empty_kinds = bytearray()
    detailed: dict[int, PolicySourceOrigin] = {}
    has_ambiguous_html = False
    line_start = 0
    for number, line in enumerate(support.iter_markdown_lines(text, keepends=True), 1):
        body = support.line_body(line)
        source = body.removeprefix("\ufeff") if number == 1 else body
        body_start = line_start + (3 if len(source) != len(body) else 0)
        ascii_source = source.isascii()
        body_end = body_start + (len(source) if ascii_source else len(source.encode("utf-8")))
        line_end = body_end + len(line) - len(body)
        row_records: list[PolicySourceRow] = []
        excluded = number <= excluded_header_lines
        while next_record is not None and next_record.line_number == number:
            if not excluded:
                if next_record.mark == "ambiguous_html":
                    has_ambiguous_html = True
                row_records.append(next_record)
            next_record = next(records, None)
        if excluded:
            row_records.append(PolicySourceRow(number, source, None, boundary="frontmatter"))
        line_ends.append(line_end)
        empty_kind = None
        if (
            not body
            and len(row_records) == 1
            and row_records[0].source == ""
            and row_records[0].mark is None
        ):
            record = row_records[0]
            if record.value == "" and record.kept_columns == () and record.boundary is None:
                empty_kind = _LIVE_EMPTY_ROW
            elif (
                record.value is None
                and record.kept_columns is None
                and record.boundary in {None, "frontmatter"}
            ):
                empty_kind = (
                    _FRONTMATTER_EMPTY_ROW
                    if record.boundary == "frontmatter"
                    else _EXCLUDED_EMPTY_ROW
                )
        empty_kinds.append(_LIVE_EMPTY_ROW if empty_kind is None else empty_kind)
        if empty_kind is not None:
            line_start = line_end
            continue
        if (not row_records and text != "\ufeff") or any(
            row.source != source for row in row_records
        ):
            raise InstructionContractValidationError(
                f"Inconsistent policy source at physical line {number}."
            )

        kept: tuple[tuple[int, int], ...] | None = None
        if len(row_records) == 1 and (columns := row_records[0].kept_columns) is not None:
            spans: list[tuple[int, int]] = []
            pieces: list[str] = []
            previous_end = 0
            byte_end = body_start
            for start, end in columns:
                if not previous_end <= start < end <= len(source):
                    raise InstructionContractValidationError(
                        f"Invalid policy source span at physical line {number}."
                    )
                piece = source[start:end]
                if ascii_source:
                    byte_start, byte_end = body_start + start, body_start + end
                else:
                    byte_start = byte_end + len(source[previous_end:start].encode("utf-8"))
                    byte_end = byte_start + len(piece.encode("utf-8"))
                spans.append((byte_start, byte_end))
                pieces.append(piece)
                previous_end = end
            if "".join(pieces) != row_records[0].value:
                raise InstructionContractValidationError(
                    f"Inconsistent policy source spans at physical line {number}."
                )
            kept = tuple(spans)
        detailed[number] = PolicySourceOrigin(
            number, line_start, body_start, body_end, line_end, tuple(row_records), kept
        )
        line_start = line_end
    if next_record is not None:
        raise InstructionContractValidationError(
            "Policy source has records outside its physical lines."
        )
    return PolicySourceOrigins(
        line_ends, empty_kinds, detailed, has_ambiguous_html=has_ambiguous_html
    )


def rendered_policy_source_row(
    raw: bytes, origins: Sequence[PolicySourceOrigin], number: int
) -> tuple[PolicySourceOrigin, bytes]:
    """Load the original row after checking its absolute and physical bounds."""
    if not 1 <= number <= len(origins):
        raise InstructionContractValidationError("Invalid rendered text block source row.")
    origin = origins[number - 1]
    if (
        origin.line_number != number
        or not 0
        <= origin.line_start
        <= origin.body_start
        <= origin.body_end
        <= origin.line_end
        <= len(raw)
    ):
        raise InstructionContractValidationError("Invalid rendered text block source row.")
    line = raw[origin.body_start : origin.body_end]
    if any(byte in line for byte in (b"\r", b"\n", b"\0")):
        raise InstructionContractValidationError("Invalid rendered text block source row.")
    return origin, line


def verify_rendered_text_block_source(
    raw: bytes,
    origins: Sequence[PolicySourceOrigin],
    block: NativePolicyTextBlock,
    *,
    owned_prefixes: dict[int, RenderedPolicyPrefix] | None = None,
    following_sibling_line: int | None = None,
    setext_underline_line: int | None = None,
) -> tuple[RenderedPolicySourceSpan, ...]:
    """Bind native text to original rows using block ends and complete row bytes.

    Owned prefixes are independently verified container consumption.
    Without a prefix the row starts at its first nonspace.
    Returned spans leave retained LF bytes for the caller to
    reconcile against consecutive eligible source rows.
    A verified following sibling or physical underline bounds Setext's final line.
    """
    if (
        not 1 <= block.start_line <= block.end_line <= len(origins)
        or block.start_column < 1
        or block.end_column < 0
        or not 0 <= block.heading_level <= 6
        or (
            following_sibling_line is not None
            and not block.start_line < following_sibling_line <= len(origins)
        )
    ):
        raise InstructionContractValidationError("Invalid rendered text block coordinates.")
    prefixes = {} if owned_prefixes is None else owned_prefixes

    def physical_row(number: int) -> tuple[PolicySourceOrigin, bytes, RenderedPolicyPrefix]:
        origin, line = rendered_policy_source_row(raw, origins, number)
        prefix = prefixes.get(number)
        if prefix is None:
            prefix = RenderedPolicyPrefix(len(line) - len(line.lstrip(b" \t")))
        offset = prefix.source_offset
        if not 0 <= offset <= len(line):
            raise InstructionContractValidationError("Invalid rendered text block source prefix.")
        if not 0 <= prefix.generated_spaces <= 3 or (
            prefix.generated_spaces and (offset == 0 or line[offset - 1] != ord("\t"))
        ):
            raise InstructionContractValidationError("Invalid rendered text block source tab.")
        return origin, line, prefix

    first, first_line, first_prefix = physical_row(block.start_line)
    first_offset = first_prefix.source_offset
    last, _last_line, _last_prefix = physical_row(block.end_line)
    if first.body_start + first_offset - first.line_start + 1 != block.start_column:
        raise InstructionContractValidationError(
            "Rendered text block start disagrees with its source."
        )

    if block.heading_level and block.start_line == block.end_line:
        heading = first_line[first_offset:]
        opening = re.match(rb"(#{1,6})(?:[ \t]+|$)", heading)
        if (
            opening is None
            or len(opening[1]) != block.heading_level
            or first_prefix.generated_spaces
        ):
            raise InstructionContractValidationError("Invalid rendered ATX heading opening.")
        # Empty ATX headings skip the trimming path when no content follows
        # the opening. Otherwise cmark records the trimmed physical width.
        cleaned = heading
        if opening.end() < len(heading):
            cleaned = heading.rstrip(b" \t")
            without_hashes = cleaned.rstrip(b"#")
            if without_hashes != cleaned and without_hashes.endswith((b" ", b"\t")):
                cleaned = without_hashes.rstrip(b" \t")
        content = cleaned[opening.end() :]
        end = first.body_start + first_offset + len(cleaned)
        if content != (block.content or b"") or end - first.line_start != block.end_column:
            raise InstructionContractValidationError(
                "Rendered ATX heading disagrees with its source."
            )
        if not content:
            return ()
        return (
            RenderedPolicySourceSpan(block.start_line, 0, len(content), end - len(content), end),
        )

    if (
        not block.content
        or not block.content.endswith(b"\n")
        or last.body_end - last.line_start != block.end_column
    ):
        raise InstructionContractValidationError(
            "Rendered text block end disagrees with its source."
        )
    retained_rows = block.content[:-1].split(b"\n")

    def match_rows(last_text_row: int) -> tuple[RenderedPolicySourceSpan, ...] | None:
        first_text_row = last_text_row - len(retained_rows) + 1
        if first_text_row < block.start_line or (
            following_sibling_line is not None and last_text_row >= following_sibling_line
        ):
            return None
        if (
            first_text_row != block.start_line
            and first_line[first_offset : first_offset + 1] != b"["
        ):
            # The native buffer can lose leading reference definitions.
            return None
        spans: list[RenderedPolicySourceSpan] = []
        retained_start = 0
        for number, retained in enumerate(retained_rows, first_text_row):
            origin, line, prefix = physical_row(number)
            offset = prefix.source_offset
            padding = prefix.generated_spaces
            if not retained.startswith(b" " * padding) or line[offset:] != retained[padding:]:
                return None
            retained_end = retained_start + len(retained)
            spans.append(
                RenderedPolicySourceSpan(
                    number,
                    retained_start + padding,
                    retained_end,
                    origin.body_start + offset,
                    origin.body_end,
                    padding,
                )
            )
            retained_start = retained_end + 1
        return tuple(spans)

    if not block.heading_level:
        matched = match_rows(block.end_line)
        if matched is not None:
            return matched
    elif block.heading_level <= 2:
        marker = b"=" if block.heading_level == 1 else b"-"
        underlines = [block.end_line - 1]
        if block.end_line == len(origins):
            underlines.append(block.end_line)
        candidates = []
        for underline in underlines:
            if (
                underline <= block.start_line
                or (setext_underline_line is not None and underline != setext_underline_line)
                or (following_sibling_line is not None and underline >= following_sibling_line)
            ):
                continue
            _origin, line, prefix = physical_row(underline)
            delimiter = line[prefix.source_offset :].rstrip(b" \t")
            if delimiter and not delimiter.strip(marker) and not prefix.generated_spaces:
                matched = match_rows(underline - 1)
                if matched is not None:
                    candidates.append(matched)
        if len(candidates) == 1:
            return candidates[0]
    raise InstructionContractValidationError(
        "Rendered text block has no unique verified original source."
    )


_RENDERED_ITEM_OPENING = re.compile(rb"(?:[-+*]|[0-9]{1,9}[.)])(?=[ \t]|$)")
_RENDERED_TASK_OPENING = re.compile(rb"\[[ xX]\](?=[ \t\v\f]|$)")
_RENDERED_FOOTNOTE_OPENING = re.compile(rb"\[\^([^\]\r\n\x00 \t]+)\]:[ \t]*")


def rendered_container_openings(
    origin: PolicySourceOrigin, line: bytes, owners: Sequence[support.RenderedNativeNode]
) -> int:
    """Verify typed owner openings at their recorded original byte columns."""
    cursor = 0
    for owner in owners:
        if owner.start_line != origin.line_number:
            raise InstructionContractValidationError("Rendered container owner has the wrong row.")
        offset = origin.line_start + owner.start_column - 1 - origin.body_start
        if not cursor <= offset <= len(line):
            raise InstructionContractValidationError("Invalid rendered container owner column.")
        prefix = line[cursor:offset]
        if owner.kind == "footnote_definition":
            first_nonspace = offset - len(prefix.lstrip(b" \t"))
            opening = _RENDERED_FOOTNOTE_OPENING.match(line, first_nonspace, offset)
            # Relocation can free an enclosing unreferenced definition.
            # Its complete original opener remains before this verified one.
            while opening is not None and opening.end() < offset:
                opening = _RENDERED_FOOTNOTE_OPENING.match(line, opening.end(), offset)
            if (
                opening is None
                or opening[1] != owner.literal
                or opening.end() != offset
                or line[offset : offset + 1]
                in {
                    b" ",
                    b"\t",
                }
            ):
                raise InstructionContractValidationError(
                    "Rendered footnote opening disagrees with its original source."
                )
            cursor = offset
            continue
        item = _RENDERED_ITEM_OPENING.match(line, offset)
        if prefix.strip(b" \t") or item is None or owner.kind not in {"item", "tasklist"}:
            raise InstructionContractValidationError(
                "Rendered list opening disagrees with its original source."
            )
        cursor = item.end()
        if owner.kind == "tasklist":
            tail = line[cursor:]
            checkbox = _RENDERED_TASK_OPENING.match(
                line, cursor + len(tail) - len(tail.lstrip(b" \t"))
            )
            if checkbox is None:
                raise InstructionContractValidationError(
                    "Rendered task opening disagrees with its original source."
                )
            cursor = checkbox.end()
    return cursor


def rendered_retained_row_prefix(
    line: bytes, cursor: int, retained: bytes
) -> RenderedPolicyPrefix | None:
    """Prove an exact row suffix, allowing only native partial-tab padding."""
    physical_start = len(line) - len(retained)
    candidates = []
    for spaces in range(4):
        offset = physical_start + spaces
        if (
            cursor <= offset <= len(line)
            and not line[cursor:offset].strip(b" \t")
            and (not spaces or (offset > cursor and line[offset - 1] == ord("\t")))
            and retained.startswith(b" " * spaces)
            and line[offset:] == retained[spaces:]
        ):
            candidates.append(RenderedPolicyPrefix(offset, spaces))
    return candidates[0] if len(candidates) == 1 else None


def rendered_native_container_openings(
    raw: bytes,
    origins: Sequence[PolicySourceOrigin],
    nodes: Sequence[support.RenderedNativeNode],
    index: int,
    *,
    physical_openers: dict[int, list[support.RenderedNativeNode]] | None = None,
) -> dict[int, list[support.RenderedNativeNode]] | None:
    """Verify typed ancestor openings, excluding units inside original quotes."""
    owners = []
    parent = nodes[index].parent
    child = index
    while parent is not None:
        if not 0 <= parent < child:
            raise InstructionContractValidationError("Invalid rendered native text ancestry.")
        ancestor = nodes[parent]
        if ancestor.kind == "block_quote":
            return None
        if ancestor.kind in {"item", "tasklist", "footnote_definition"}:
            owners.append(ancestor)
        child, parent = parent, ancestor.parent
    if nodes[child].kind != "document":
        raise InstructionContractValidationError("Rendered native text has no document owner.")

    openings: dict[int, list[support.RenderedNativeNode]] = {}
    for owner in reversed(owners):
        openings.setdefault(owner.start_line, []).append(owner)
    for number, row_owners in openings.items():
        origin, line = rendered_policy_source_row(raw, origins, number)
        # Referenced definitions are reparented by the native parser.
        # Rule out a source quote even if its opener precedes this block.
        footnote = next(
            (owner for owner in row_owners if owner.kind == "footnote_definition"), None
        )
        if footnote is not None:
            if consume_blockquote_prefix(line.decode("utf-8"))[0]:
                return None
            if physical_openers is not None:
                recovered = []
                for owner in physical_openers.get(number, ()):
                    if owner.start_column >= footnote.start_column:
                        break
                    if (owner.end_line, owner.end_column) < (
                        footnote.end_line,
                        footnote.end_column,
                    ):
                        continue
                    if owner.kind == "block_quote":
                        offset = origin.line_start + owner.start_column - 1 - origin.body_start
                        if not 0 <= offset < len(line) or line[offset] != ord(">"):
                            raise InstructionContractValidationError(
                                "Invalid original footnote quote."
                            )
                        return None
                    recovered.append(owner)
                if recovered:
                    row_owners[:0] = recovered
        rendered_container_openings(origin, line, row_owners)
    return openings


def verify_rendered_native_text_source(
    raw: bytes,
    origins: Sequence[PolicySourceOrigin],
    nodes: Sequence[support.RenderedNativeNode],
    index: int,
    *,
    physical_openers: dict[int, list[support.RenderedNativeNode]] | None = None,
) -> tuple[RenderedPolicySourceSpan, ...]:
    """Reconcile a native paragraph or heading with original container prefixes."""
    if not 0 <= index < len(nodes) or nodes[index].kind not in {"paragraph", "heading"}:
        raise InstructionContractValidationError("Invalid rendered native text node.")
    node = nodes[index]
    openings = rendered_native_container_openings(
        raw, origins, nodes, index, physical_openers=physical_openers
    )
    if openings is None:
        return ()
    if not node.start_line:
        return verify_rendered_table_predecessor(raw, origins, nodes, index, openings)

    start, line = rendered_policy_source_row(raw, origins, node.start_line)
    cursor = rendered_container_openings(start, line, openings.get(node.start_line, ()))
    start_offset = start.line_start + node.start_column - 1 - start.body_start
    if not cursor <= start_offset <= len(line) or line[cursor:start_offset].strip(b" \t"):
        raise InstructionContractValidationError(
            "Rendered native text start disagrees with its container."
        )
    start_prefix = RenderedPolicyPrefix(start_offset)
    block = NativePolicyTextBlock(
        node.start_line,
        node.start_column,
        node.end_line,
        node.end_column,
        node.content,
        node.heading_level,
    )
    if node.heading_level and node.start_line == node.end_line:
        return verify_rendered_text_block_source(
            raw, origins, block, owned_prefixes={node.start_line: start_prefix}
        )
    if not node.content or not node.content.endswith(b"\n"):
        raise InstructionContractValidationError("Rendered native text has no retained rows.")

    following_line = None
    if node.next_sibling is not None:
        if not index < node.next_sibling < len(nodes):
            raise InstructionContractValidationError("Invalid rendered native text sibling.")
        sibling = nodes[node.next_sibling]
        if node.parent != sibling.parent:
            raise InstructionContractValidationError("Invalid rendered native text sibling owner.")
        if sibling.kind != "footnote_definition" and sibling.start_line > node.start_line:
            following_line = sibling.start_line

    # A complete one-row paragraph needs no second container walk. Its
    # retained text starts with a non-padding byte, so the verified suffix
    # cannot also be explained by native partial-tab spaces.
    if (
        node.kind == "paragraph"
        and not node.heading_level
        and node.start_line == node.end_line
        and node.start_column > 0
        and node.end_column == start.body_end - start.line_start
        and (following_line is None or following_line <= len(origins))
        and len(node.content) > 1
        and node.content[0] != ord(" ")
        and line[start_offset:] == node.content[:-1]
    ):
        return (
            RenderedPolicySourceSpan(
                node.start_line,
                0,
                len(node.content) - 1,
                start.body_start + start_offset,
                start.body_end,
            ),
        )

    retained_rows = node.content[:-1].split(b"\n")
    underlines: list[int | None] = [None] if not node.heading_level else [node.end_line - 1]
    if node.heading_level and node.end_line == len(origins):
        underlines.append(node.end_line)
    candidates = []
    for underline in underlines:
        last = node.end_line if underline is None else underline - 1
        first = last - len(retained_rows) + 1
        if first < node.start_line or (following_line is not None and last >= following_line):
            continue
        prefixes = {node.start_line: start_prefix}
        for number, retained in enumerate(retained_rows, first):
            origin, line = rendered_policy_source_row(raw, origins, number)
            cursor = rendered_container_openings(origin, line, openings.get(number, ()))
            prefix = rendered_retained_row_prefix(line, cursor, retained)
            if prefix is None or (
                number == node.start_line and prefix.source_offset != start_offset
            ):
                break
            prefixes[number] = prefix
        else:
            if underline is not None:
                if following_line is not None and underline >= following_line:
                    continue
                origin, line = rendered_policy_source_row(raw, origins, underline)
                cursor = rendered_container_openings(origin, line, openings.get(underline, ()))
                mark = b"=" if node.heading_level == 1 else b"-"
                delimiter = line[cursor:].strip(b" \t")
                if not delimiter or delimiter.strip(mark):
                    continue
                prefixes[underline] = RenderedPolicyPrefix(line.index(mark, cursor))
            candidates.append(
                verify_rendered_text_block_source(
                    raw,
                    origins,
                    block,
                    owned_prefixes=prefixes,
                    following_sibling_line=following_line,
                    setext_underline_line=underline,
                )
            )
    if len(candidates) != 1:
        raise InstructionContractValidationError(
            "Rendered native text has no unique verified original source."
        )
    return candidates[0]


def verify_rendered_table_cells(
    row: bytes,
    native_cells: tuple[NativePolicyTableCell, ...],
    *,
    native_column_base: int,
    header: bool = False,
) -> tuple[tuple[int, int] | None, ...]:
    """Prove retained cell ranges against the complete native row in ordinal order.

    The caller supplies one physical UTF-8 row after its verified container
    prefix and first nonspace. The native coordinate base comes from the
    owning table and can differ from the physical row's byte position.
    """
    if native_column_base < 1 or not native_cells or b"\n" in row or b"\r" in row:
        raise InstructionContractValidationError("Invalid rendered table row evidence.")

    # The pinned table scanner treats every immediately backslash-prefixed
    # pipe as content, even after another backslash. After a delimiter it
    # consumes a broader whitespace set than the native cell's text trim.
    source_cells: list[tuple[int, int, int]] = []
    span_start = cell_start = 0
    for delimiter in re.finditer(rb"(?<!\\)\|", row):
        end = delimiter.start()
        if end:
            source_cells.append((span_start, cell_start, end))
        span_start = cell_start = end + 1
        while cell_start < len(row) and row[cell_start] in b" \t\v\f":
            cell_start += 1
    if cell_start < len(row):
        source_cells.append((span_start, cell_start, len(row)))
    if not source_cells or (header and len(source_cells) != len(native_cells)):
        raise InstructionContractValidationError("Rendered table row has inconsistent cell count.")

    spans: list[tuple[int, int] | None] = []
    for index, native in enumerate(native_cells):
        if index >= len(source_cells):
            if native != NativePolicyTableCell(0, 0, None):
                raise InstructionContractValidationError(
                    "Rendered table padding has inconsistent evidence."
                )
            spans.append(None)
            continue
        start, content_start, end = source_cells[index]
        expected = NativePolicyTableCell(
            native_column_base + start,
            native_column_base + end - 1,
            row[content_start:end].replace(rb"\|", b"|").strip(b" \t\r\n"),
        )
        if native != expected:
            raise InstructionContractValidationError(
                f"Rendered table source disagrees with native cell {index + 1}."
            )
        spans.append((start, end))
    return tuple(spans)


def rendered_native_children(
    nodes: Sequence[support.RenderedNativeNode], parent: int
) -> Iterator[int]:
    """Traverse only direct children of a native preorder node."""
    index = parent + 1
    if index >= len(nodes) or nodes[index].parent != parent:
        return
    while True:
        yield index
        sibling = nodes[index].next_sibling
        if sibling is None:
            return
        if not index < sibling < len(nodes) or nodes[sibling].parent != parent:
            raise InstructionContractValidationError("Invalid rendered native sibling evidence.")
        index = sibling


def rendered_table_header_source(
    raw: bytes,
    origins: Sequence[PolicySourceOrigin],
    nodes: Sequence[support.RenderedNativeNode],
    index: int,
    openings: dict[int, list[support.RenderedNativeNode]],
) -> tuple[tuple[RenderedPolicySourceSpan, ...], tuple[int, ...]]:
    """Verify the table's retained rows, native header and original delimiter."""
    table = nodes[index]
    if table.kind != "table" or not table.content or not table.content.endswith(b"\n"):
        raise InstructionContractValidationError("Invalid rendered native table content.")
    rows = tuple(rendered_native_children(nodes, index))
    if not rows or nodes[rows[0]].kind != "table_header":
        raise InstructionContractValidationError("Rendered native table has no verified header.")
    header = nodes[rows[0]]
    if (header.start_line, header.start_column, header.end_line, header.end_column) != (
        table.start_line,
        table.start_column,
        table.start_line,
        table.start_column + len(table.content) - 2,
    ):
        raise InstructionContractValidationError(
            "Invalid rendered native table header coordinates."
        )

    retained_start = 0
    spans = []
    for number, retained in enumerate(table.content[:-1].split(b"\n"), table.start_line):
        origin, line = rendered_policy_source_row(raw, origins, number)
        cursor = rendered_container_openings(origin, line, openings.get(number, ()))
        prefix = rendered_retained_row_prefix(line, cursor, retained)
        if prefix is None or (
            number == table.start_line
            and origin.body_start + prefix.source_offset - origin.line_start + 1
            != table.start_column
        ):
            raise InstructionContractValidationError(
                "Rendered native table content disagrees with its original rows."
            )
        retained_end = retained_start + len(retained)
        spans.append(
            RenderedPolicySourceSpan(
                number,
                retained_start + prefix.generated_spaces,
                retained_end,
                origin.body_start + prefix.source_offset,
                origin.body_end,
                prefix.generated_spaces,
            )
        )
        retained_start = retained_end + 1

    header_span = spans[-1]
    header_cells = tuple(rendered_native_children(nodes, rows[0]))
    if header_span.generated_prefix_spaces or not header_cells:
        raise InstructionContractValidationError("Invalid rendered physical table header.")
    delimiter_number = header_span.line_number + 1
    origin, line = rendered_policy_source_row(raw, origins, delimiter_number)
    cursor = rendered_container_openings(origin, line, openings.get(delimiter_number, ()))
    delimiter = line[cursor:].lstrip(b" \t").rstrip(b" \t\v\f")
    delimiter = delimiter.removeprefix(b"|").removesuffix(b"|")
    markers = delimiter.split(b"|")
    if (
        table.end_line != header_span.line_number + len(rows)
        or len(markers) != len(header_cells)
        or any(not re.fullmatch(rb"[ \t\v\f]*:?-+:?[ \t\v\f]*", marker) for marker in markers)
    ):
        raise InstructionContractValidationError("Rendered native table delimiter disagrees.")
    header_raw = raw[header_span.source_start : header_span.source_end]
    rendered_table_row_cells(
        nodes,
        header_cells,
        header_raw,
        table.start_column + header_span.retained_start,
        table.start_line,
        header=True,
    )
    end, _line = rendered_policy_source_row(raw, origins, table.end_line)
    if table.end_column != end.body_end - end.line_start:
        raise InstructionContractValidationError("Rendered native table end disagrees.")
    return tuple(spans), rows


def rendered_table_row_cells(
    nodes: Sequence[support.RenderedNativeNode],
    cells: tuple[int, ...],
    raw: bytes,
    base: int,
    native_line: int,
    *,
    header: bool = False,
) -> tuple[tuple[int, int] | None, ...]:
    """Prove every retained typed cell and distinguish autocorrected padding."""
    evidence = []
    for index in cells:
        node = nodes[index]
        if (
            node.kind != "table_cell"
            or node.start_line != native_line
            or node.end_line != native_line
        ):
            raise InstructionContractValidationError("Invalid rendered native table cell evidence.")
        evidence.append(NativePolicyTableCell(node.start_column, node.end_column, node.content))
    return verify_rendered_table_cells(raw, tuple(evidence), native_column_base=base, header=header)


def rendered_table_text_spans(
    raw: bytes,
    spans: Sequence[RenderedPolicySourceSpan],
    left: int,
    right: int,
) -> tuple[RenderedPolicySourceSpan, ...]:
    """Map the pinned table transform while preserving the original source bytes."""
    projected: list[RenderedPolicySourceSpan] = []
    removed = 0
    for span in spans:
        width = span.source_end - span.source_start
        start = min(width, max(0, left - span.retained_start))
        end = min(width, max(0, right - span.retained_start))
        position = min(max(span.retained_start, left), right) - left - removed
        virtual_spaces = max(
            0,
            min(span.retained_start, right)
            - max(span.retained_start - span.generated_prefix_spaces, left),
        )

        def append(
            first: int, last: int, retained: int, original: RenderedPolicySourceSpan = span
        ) -> None:
            nonlocal position, virtual_spaces
            if first == last:
                return
            if len(projected) >= 262_144:
                raise support.RenderedPhraseEvidenceError("table source spans exceed their limit")
            projected.append(
                RenderedPolicySourceSpan(
                    original.line_number,
                    position,
                    position + retained,
                    original.source_start + first,
                    original.source_start + last,
                    virtual_spaces,
                )
            )
            position += retained
            virtual_spaces = 0

        append(0, start, 0)
        cursor = start
        source = raw[span.source_start : span.source_end]
        for escape in re.finditer(rb"\\\|", source[start:end]):
            slash = start + escape.start()
            append(cursor, slash, slash - cursor)
            # This source byte belongs to the unit even though cmark drops it.
            append(slash, slash + 1, 0)
            removed += 1
            cursor = slash + 1
        append(cursor, end, end - cursor)
        append(end, width, 0)
    return tuple(projected)


def verify_rendered_table_predecessor(
    raw: bytes,
    origins: Sequence[PolicySourceOrigin],
    nodes: Sequence[support.RenderedNativeNode],
    index: int,
    openings: dict[int, list[support.RenderedNativeNode]],
) -> tuple[RenderedPolicySourceSpan, ...]:
    """Bind a synthetic paragraph via the adjacent table retaining its inputs."""
    node = nodes[index]
    table_index = node.next_sibling
    if (
        node.kind != "paragraph"
        or (node.start_line, node.start_column, node.end_line, node.end_column) != (0, 0, 0, 0)
        or table_index is None
        or not index < table_index < len(nodes)
        or nodes[table_index].parent != node.parent
    ):
        raise InstructionContractValidationError("Invalid rendered table predecessor ownership.")
    spans, _rows = rendered_table_header_source(raw, origins, nodes, table_index, openings)
    content = nodes[table_index].content
    if content is None:
        raise InstructionContractValidationError(
            "Rendered table predecessor has no retained input."
        )
    prior = content[: spans[-1].retained_start]
    trimmed = prior.strip(b" \t\r\n")
    if not trimmed or trimmed.replace(rb"\|", b"|") != node.content:
        raise InstructionContractValidationError("Rendered table predecessor bytes disagree.")
    left = len(prior) - len(prior.lstrip(b" \t\r\n"))
    return rendered_table_text_spans(raw, spans[:-1], left, left + len(trimmed))


def verify_rendered_native_table_units(
    raw: bytes,
    origins: Sequence[PolicySourceOrigin],
    nodes: Sequence[support.RenderedNativeNode],
    index: int,
    *,
    physical_openers: dict[int, list[support.RenderedNativeNode]] | None = None,
) -> tuple[RenderedPolicyUnitSource, ...]:
    """Map each physically retained cell to a separate native phrase unit."""
    if not 0 <= index < len(nodes) or nodes[index].kind != "table":
        raise InstructionContractValidationError("Invalid rendered native table node.")
    openings = rendered_native_container_openings(
        raw, origins, nodes, index, physical_openers=physical_openers
    )
    if openings is None:
        return ()
    table = nodes[index]
    spans, rows = rendered_table_header_source(raw, origins, nodes, index, openings)
    header = spans[-1]
    units = []
    width = len(tuple(rendered_native_children(nodes, rows[0])))
    for ordinal, row_index in enumerate(rows):
        is_header = not ordinal
        row_node = nodes[row_index]
        cells = tuple(rendered_native_children(nodes, row_index))
        number = header.line_number + ordinal + bool(ordinal)
        if is_header:
            native_line = table.start_line
            row_offset = header.source_start
            row = raw[row_offset : header.source_end]
        else:
            native_line = number
            origin, physical = rendered_policy_source_row(raw, origins, number)
            cursor = rendered_container_openings(origin, physical, openings.get(number, ()))
            row = physical[cursor:].lstrip(b" \t")
            row_offset = origin.body_end - len(row)
            if (
                row_node.kind != "table_row"
                or row_node.start_line != number
                or row_node.end_line != number
                or row_node.start_column != table.start_column
                or row_node.end_column != origin.body_end - origin.line_start
            ):
                raise InstructionContractValidationError("Invalid rendered native table row.")
        if len(cells) != width:
            raise InstructionContractValidationError("Invalid rendered native table width.")
        base = table.start_column + (header.retained_start if is_header else 0)
        ranges = rendered_table_row_cells(nodes, cells, row, base, native_line, header=is_header)
        for cell, bounds in zip(cells, ranges, strict=True):
            if bounds is None:
                continue
            start, end = bounds
            source = row[start:end]
            left_padding = b" \t\v\f" if start else b" \t"
            left = len(source) - len(source.lstrip(left_padding))
            right = max(left, len(source.rstrip(b" \t")))
            span = RenderedPolicySourceSpan(
                number, 0, len(source), row_offset + start, row_offset + end
            )
            cell_spans = rendered_table_text_spans(raw, (span,), left, right)
            units.append(RenderedPolicyUnitSource(cell, cell_spans))
    return tuple(units)


def iter_eligible_rendered_source_run_pieces(
    raw: bytes,
    origins: Sequence[PolicySourceOrigin],
    unit: RenderedPolicyUnitSource,
) -> Iterator[tuple[tuple[int, int, bool], ...]]:
    """Project one verified unit into uninterrupted literal original-source runs."""
    exclusions = unit.inline_exclusions
    raw_end = len(raw)

    def utf8_boundary(offset: int) -> bool:
        return offset == raw_end or raw[offset] & 0xC0 != 0x80

    previous_exclusion = 0
    for start, end in exclusions:
        if (
            not previous_exclusion <= start < end <= raw_end
            or not utf8_boundary(start)
            or not utf8_boundary(end)
            or not unit.spans
            or start < unit.spans[0].source_start
            or end > unit.spans[-1].source_end
        ):
            raise InstructionContractValidationError("Invalid rendered source exclusion interval.")
        previous_exclusion = end

    def exclusions_from(start: int) -> int:
        return max(0, bisect_right(exclusions, (start, raw_end + 1)) - 1)

    def bridge_is_unmasked(start: int, end: int) -> bool:
        index = exclusions_from(start)
        if index < len(exclusions) and exclusions[index][1] <= start:
            index += 1
        return index == len(exclusions) or exclusions[index][0] >= end

    def exclude(start: int, end: int) -> Iterator[tuple[int, int]]:
        for index in range(exclusions_from(start), len(exclusions)):
            cut_start, cut_end = exclusions[index]
            if cut_start >= end:
                break
            if cut_end <= start:
                continue
            if start < cut_start:
                yield start, cut_start
            start = cut_end
            if start >= end:
                return
        if start < end:
            yield start, end

    def eligible(
        origin: PolicySourceOrigin, span: RenderedPolicySourceSpan
    ) -> Iterator[tuple[int, int]]:
        kept = origin.kept_spans or ()
        first = max(0, bisect_right(kept, (span.source_start, raw_end + 1)) - 1)
        for index in range(first, len(kept)):
            allowed_start, allowed_end = kept[index]
            if allowed_start >= span.source_end:
                break
            start = max(allowed_start, span.source_start)
            end = min(allowed_end, span.source_end)
            if start < end:
                yield from exclude(start, end)

    parts: list[tuple[int, int, bool]] = []
    previous_span: RenderedPolicySourceSpan | None = None
    previous_line: PolicySourceOrigin | None = None
    source_end = 0
    retained_end = 0
    piece_end = 0
    for span in unit.spans:
        if not 1 <= span.line_number <= len(origins):
            raise InstructionContractValidationError("Rendered source span has no physical line.")
        origin = origins[span.line_number - 1]
        if (
            origin.line_number != span.line_number
            or not source_end <= span.source_start <= span.source_end <= raw_end
            or not retained_end <= span.retained_start <= span.retained_end
            or not origin.body_start <= span.source_start <= span.source_end <= origin.body_end
            or not utf8_boundary(span.source_start)
            or not utf8_boundary(span.source_end)
            or not 0 <= span.generated_prefix_spaces <= 3
            or (
                span.generated_prefix_spaces
                and (
                    span.source_start == origin.body_start
                    or raw[span.source_start - 1] != ord("\t")
                )
            )
            or (
                origin.kept_spans is not None
                and (len(origin.records) != 1 or origin.records[0].mark is not None)
            )
        ):
            raise InstructionContractValidationError(
                "Rendered source spans have inconsistent coordinates."
            )
        source_end, retained_end = span.source_end, span.retained_end
        for start, end in eligible(origin, span):
            if not utf8_boundary(start) or not utf8_boundary(end):
                raise InstructionContractValidationError(
                    "A rendered source run splits a UTF-8 character."
                )
            if previous_span is not None and previous_line is not None:
                joined = previous_line.line_number == origin.line_number and piece_end == start
                if (
                    previous_line.line_number + 1 == origin.line_number
                    and piece_end == previous_span.source_end == previous_line.body_end
                    and previous_line.line_end == origin.line_start
                    and raw[piece_end : origin.line_start] in {b"\n", b"\r", b"\r\n"}
                    and start == span.source_start
                    and origin.kept_spans
                    and origin.kept_spans[0][0] == origin.body_start
                    and origin.kept_spans[0][1] >= start
                    and span.retained_start
                    == previous_span.retained_end + 1 + span.generated_prefix_spaces
                    and bridge_is_unmasked(piece_end, start)
                ):
                    # A consumed inline range can also cover the raw line
                    # ending or prefix, even when neither visible edge moved.
                    parts.append((piece_end, origin.line_start, True))
                    joined = True
                if not joined:
                    yield tuple(parts)
                    parts = []
            parts.append((start, end, False))
            previous_span, previous_line, piece_end = span, origin, end
    if parts:
        yield tuple(parts)


def eligible_rendered_source_runs(
    raw: bytes,
    origins: Sequence[PolicySourceOrigin],
    unit: RenderedPolicyUnitSource,
) -> tuple[bytes, ...]:
    """Materialize the verified physical runs with normalized line endings."""
    return tuple(
        b"".join(b"\n" if line_break else raw[start:end] for start, end, line_break in run)
        for run in iter_eligible_rendered_source_run_pieces(raw, origins, unit)
    )


def rendered_reachable_footnotes(
    nodes: Sequence[support.RenderedNativeNode],
    units: Sequence[RenderedPolicyUnitSource],
    visible_references: set[int],
) -> set[int | None]:
    """Follow live reference edges from document units to visible footnote units."""
    references_by_owner: dict[int | None, list[int]] = {}
    for unit in units:
        for reference in unit.live_footnote_references:
            if reference not in visible_references:
                continue
            if not 0 <= reference < len(nodes) or nodes[reference].kind != "footnote_reference":
                raise InstructionContractValidationError("Invalid rendered footnote reference.")
            target = nodes[reference].footnote_target
            if (
                target is None
                or not 0 <= target < len(nodes)
                or nodes[target].kind != "footnote_definition"
            ):
                raise InstructionContractValidationError(
                    "Rendered footnote has no verified target."
                )
            references_by_owner.setdefault(unit.footnote_owner, []).append(target)
    reached: set[int | None] = {None}
    pending: list[int | None] = [None]
    while pending:
        owner = pending.pop()
        for target in references_by_owner.get(owner, ()):
            if target not in reached:
                reached.add(target)
                pending.append(target)
    return reached


def claude_rendered_phrase_sources(
    source: str, loaded: support.ClaudeImportSource
) -> tuple[bytes, int, int]:
    """Map the selected native view to verified original byte coordinates."""
    without_bom = source.removeprefix("\ufeff")
    end = loaded.frontmatter_end
    if end is None or not 0 < end <= len(without_bom):
        raise support.RenderedPhraseEvidenceError("the selected Claude header bound is invalid")
    prefix = without_bom[:end]
    retained = without_bom[end:].encode("utf-8")
    selected = loaded.text.encode("utf-8")
    padding = prefix.count("\n")
    if selected != b"\n" * padding + retained:
        raise support.RenderedPhraseEvidenceError(
            "the selected Claude source does not map to the original suffix"
        )
    shift = len(source.encode("utf-8")) - len(retained) - padding

    return selected, shift, padding


def passive_claude_html(literal: bytes) -> bool:
    """Recognize complete inert comments without accepting an early HTML5 close."""
    offset = 0
    whitespace = b" \t\r\n\f"
    while offset < len(literal):
        while offset < len(literal) and literal[offset] in whitespace:
            offset += 1
        if offset == len(literal):
            break
        if not literal.startswith(b"<!--", offset):
            return False
        start = offset + 4
        end = literal.find(b"-->", start)
        if end == -1:
            return False
        body = literal[start:end]
        if b"--!>" in body or b"<!--" in body or body.startswith((b">", b"->")):
            return False
        offset = end + 3
    return True


ClaudeSpanAction = Literal["visible", "hidden", "close"]


class UnverifiedClaudeHtmlPlacement(support.RenderedPhraseEvidenceError):
    """The original native source is available but its HTML placement is unproved."""


@dataclass(frozen=True, slots=True)
class ClaudeOriginalHtmlContext:
    """Original native HTML effects and the units with unproved placement."""

    hidden_after: int | None
    active_spans: dict[int, dict[int, ClaudeSpanAction]]
    unverified_units: range
    nested_references: dict[int, set[int]]
    nested_link_units: set[int]


def claude_original_html_context(
    tree: support.RenderedNativeTree,
) -> ClaudeOriginalHtmlContext:
    """Classify authored HTML whose effects follow from its native ownership."""
    inline_context: list[tuple[int | None, bool, bool]] = []
    authored_bytes = 0
    root: tuple[int, bytes] | None = None
    spans: dict[int, dict[int, ClaudeSpanAction]] = {}
    depths: dict[int, int] = {}
    nested_references: dict[int, set[int]] = {}
    nested_link_units: set[int] = set()
    generated = {
        "document",
        "paragraph",
        "heading",
        "text",
        "softbreak",
        "linebreak",
        "code",
        "code_block",
        "thematic_break",
        "block_quote",
        "list",
        "item",
        "tasklist",
        "emph",
        "strong",
        "strikethrough",
        "link",
        "image",
        "footnote_reference",
        "footnote_definition",
        "table",
        "table_header",
        "table_row",
        "table_cell",
    }
    closes_paragraph = {
        "paragraph",
        "heading",
        "list",
        "block_quote",
        "thematic_break",
        "code_block",
        "table",
        "footnote_definition",
    }
    for index, node in enumerate(tree.nodes):
        owner, under_link, under_image = (
            inline_context[node.parent] if node.parent is not None else (None, False, False)
        )
        if node.kind in {"paragraph", "heading", "table_cell"}:
            owner = index
        if under_link and not under_image and node.kind in {"link", "footnote_reference"}:
            if owner is None:
                raise support.RenderedPhraseEvidenceError(
                    "an original nested anchor has no native content unit"
                )
            if node.kind == "footnote_reference":
                nested_references.setdefault(owner, set()).add(index)
            else:
                nested_link_units.add(owner)
        inline_context.append(
            (owner, under_link or node.kind == "link", under_image or node.kind == "image")
        )
        if node.kind in {"html_inline", "html_block"}:
            # The pinned renderer emits image descendants into an escaped alt
            # attribute. Original authoring validation still checks their tags.
            if node.kind == "html_inline" and under_image:
                continue
            literal = tree.authored_html(index)
            authored_bytes += len(literal)
            if authored_bytes > MAXIMUM_INPUT_BYTES:
                raise support.RenderedPhraseEvidenceError("original HTML exceeds its byte limit")
            if passive_claude_html(literal):
                continue
            tag = literal.strip(b" \t\r\n\f").lower()
            parent = node.parent
            if (
                node.kind == "html_inline"
                and parent is not None
                and tree.nodes[parent].kind in {"paragraph", "heading", "table_cell"}
            ):
                action: ClaudeSpanAction
                if tag == b"</span>":
                    action = "close"
                elif tag == b"<span hidden>":
                    action = "hidden"
                elif tag == b"<span>" or re.fullmatch(rb'<span (?:id|class)="[a-z0-9 _-]+">', tag):
                    action = "visible"
                else:
                    raise UnverifiedClaudeHtmlPlacement(
                        "the original inline HTML context cannot be verified"
                    )
                depth = depths.get(parent, 0) + (-1 if action == "close" else 1)
                if depth < 0:
                    raise UnverifiedClaudeHtmlPlacement(
                        "an original span closes an unverified earlier HTML element"
                    )
                depths[parent] = depth
                spans.setdefault(parent, {})[index] = action
                continue
            if (
                root is not None
                or node.kind != "html_block"
                or node.parent != 0
                or (
                    tag
                    not in {
                        b"<div hidden>",
                        b"<p hidden>",
                        b"<div>",
                        b"<article>",
                        b"<table>",
                        b"<table hidden>",
                    }
                    and re.fullmatch(
                        rb'<div (?:id|class|title)=(?:[a-z0-9_-]+|"[a-z0-9 _-]+")>', tag
                    )
                    is None
                )
            ):
                raise UnverifiedClaudeHtmlPlacement(
                    "the original HTML placement cannot be verified for the required phrase"
                )
            root = index, tag
        elif node.kind not in generated:
            raise UnverifiedClaudeHtmlPlacement("the original native context is unknown")
        elif (
            root is not None
            and root[1] == b"<p hidden>"
            and node.parent == 0
            and node.kind not in closes_paragraph
        ):
            raise UnverifiedClaudeHtmlPlacement(
                "the original hidden paragraph boundary cannot be verified"
            )
    if any(depths.values()):
        raise UnverifiedClaudeHtmlPlacement("an original inline span remains open")
    # Generated root blocks close an open paragraph, whereas no generated
    # sibling or passive comment closes the uniquely open authored div.
    hidden_after = root[0] if root is not None and root[1] == b"<div hidden>" else None
    unverified = range(0)
    if root is not None and root[1] in {b"<table>", b"<table hidden>"}:
        # A generated table opener ends the authored table in fragment mode.
        # Its nodes and containing block may have moved during repair.
        recovery = next(
            (
                index
                for index, node in enumerate(tree.nodes)
                if index > root[0] and node.kind == "table"
            ),
            None,
        )
        end = None
        if recovery is not None:
            while (parent := tree.nodes[recovery].parent) is not None and parent != 0:
                recovery = parent
            # Virtual definitions share one rendered footnote container.
            # Their native sibling edge does not close that HTML container.
            if tree.nodes[recovery].kind != "footnote_definition":
                end = tree.nodes[recovery].next_sibling
        unverified = range(root[0] + 1, len(tree.nodes) if end is None else end)
    return ClaudeOriginalHtmlContext(
        hidden_after, spans, unverified, nested_references, nested_link_units
    )


def apply_claude_original_span_visibility(
    unit: RenderedPolicyUnitSource, spans: dict[int, ClaudeSpanAction]
) -> RenderedPolicyUnitSource:
    """Mask original hidden source and footnote references inside balanced spans."""
    html = {index for index, _start, _end in unit.authored_html_ranges}
    if not spans.keys() <= html:
        raise support.RenderedPhraseEvidenceError(
            "an original visibility span has no verified source bounds"
        )
    boundaries: dict[int, tuple[bool, bool]] = {}
    hidden_openers: list[bool] = []
    hidden_depth = 0
    visible_references: list[int] = []
    for index in sorted(html.union(unit.live_footnote_references)):
        if index not in html:
            if not hidden_depth:
                visible_references.append(index)
            continue
        before = bool(hidden_depth)
        action = spans.get(index)
        if action == "close":
            hidden_depth -= hidden_openers.pop()
        elif action is not None:
            hidden_openers.append(action == "hidden")
            hidden_depth += action == "hidden"
        boundaries[index] = before, bool(hidden_depth)
    return replace(
        mask_rendered_hidden_source(unit, boundaries),
        live_footnote_references=tuple(visible_references),
    )


def project_original_nested_anchors(
    runtime: support.RenderedPhraseRuntime,
    tree: support.RenderedNativeTree,
    owner: int,
    nested: set[int],
    spans: dict[int, ClaudeSpanAction],
) -> tuple[str, str | None, dict[int, tuple[int, str, bytes | None]]] | None:
    """Project one native root paragraph without including authored text."""
    nodes = tree.nodes
    unit = nodes[owner]
    if unit.kind != "paragraph" or unit.parent != 0:
        return None
    links: set[int] = set()
    for index in nested:
        parent = nodes[index].parent
        if parent is None or nodes[parent].kind != "link" or nodes[parent].parent != owner:
            return None
        links.add(parent)
    depth = 0
    for index in sorted(spans.keys() | links):
        if index in links:
            if depth:
                return None
        else:
            depth += -1 if spans[index] == "close" else 1
    position = None
    if runtime.options & 2:  # CMARK_OPT_SOURCEPOS
        position = f"{unit.start_line}:{unit.start_column}-{unit.end_line}:{unit.end_column}"
    sourcepos = f' data-sourcepos="{position}"' if position is not None else ""
    markup = [f"<p{sourcepos}>", original_reference_marker(owner, "b")]
    references: dict[int, tuple[int, str, bytes | None]] = {}
    tags = {"link": "a", "emph": "em", "strong": "strong", "strikethrough": "del"}
    work = [(index, False) for index in reversed(tuple(rendered_native_children(nodes, owner)))]
    while work:
        index, closing = work.pop()
        node = nodes[index]
        if closing:
            markup.append(f"</{tags[node.kind]}>")
        elif node.kind in tags:
            href = ' href="/"' if node.kind == "link" else ""
            markup.append(f"<{tags[node.kind]}{href}>")
            work.append((index, True))
            work.extend(
                (child, False) for child in reversed(tuple(rendered_native_children(nodes, index)))
            )
        elif node.kind in {"text", "code"} and node.literal is not None:
            # Preserve the HTML5 whitespace classes. No source spelling is needed.
            content = re.sub(rb"[^ \t\r\n\f]+", b"x", node.literal).decode("ascii")
            markup.append(f"<code>{content}</code>" if node.kind == "code" else content)
        elif node.kind in {"softbreak", "linebreak"}:
            markup.append("<br />\n" if node.kind == "linebreak" else "\n")
        elif node.kind == "image":
            markup.append('<img src="/" alt="x" />')
        elif (
            node.kind == "footnote_reference"
            and node.literal is not None
            and node.literal.isdigit()
            and node.footnote_target is not None
        ):
            references[index] = owner, node.kind, node.literal
            anchor = (
                f'<sup class="footnote-ref"><a id="ref-{index}" '
                f'href="#note-{node.footnote_target}" data-footnote-ref>'
                f'{node.literal.decode("ascii")}</a></sup>'
            )
            markup.extend(
                (
                    original_reference_marker(index, "b"),
                    anchor,
                    original_reference_marker(index, "e"),
                )
            )
        elif node.kind == "html_inline":
            if (action := spans.get(index)) is not None:
                markup.append(
                    {"close": "</span>", "visible": "<span>", "hidden": "<span hidden>"}[action]
                )
            elif not passive_claude_html(tree.authored_html(index)):
                return None
        else:
            return None
    markup.extend((original_reference_marker(owner, "e"), "</p>"))
    return "".join(markup), position, references


_ORIGINAL_REFERENCE_MARKER_PREFIX = "codex-original-note:"


def original_reference_marker(index: int, edge: str) -> str:
    return f"<!--{_ORIGINAL_REFERENCE_MARKER_PREFIX}{index}:{edge}-->"


def prove_original_nested_reference_visibility(
    runtime: support.RenderedPhraseRuntime,
    tree: support.RenderedNativeTree,
    owner: int,
    nested: set[int],
    spans: dict[int, ClaudeSpanAction],
    *,
    remaining_bytes: int,
) -> tuple[set[int] | None, int]:
    """Check the known repaired anchor shape in one source-neutral fragment."""
    from xml.etree.ElementTree import Comment, Element

    if remaining_bytes <= 0:
        return None, 0
    projection = project_original_nested_anchors(runtime, tree, owner, nested, spans)
    if projection is None:
        return None, 0
    fragment, position, references = projection
    cost = len(fragment)
    if cost > remaining_bytes:
        return None, cost
    prefix = _ORIGINAL_REFERENCE_MARKER_PREFIX
    maximum_nodes = 1_048_576
    try:
        root = support.parse_rendered_html_fragment(
            runtime.html5lib, fragment, maximum_nodes=maximum_nodes
        )
    except (
        support.RenderedPhraseEvidenceError,
        AssertionError,
        AttributeError,
        MemoryError,
        RuntimeError,
        TypeError,
        ValueError,
    ):
        # An unavailable fragment contributes no original-placement proof.
        return None, cost
    if not isinstance(root, Element):
        return None, cost
    order: dict[Element, int] = {}
    parents: dict[Element, Element] = {}
    markers: dict[str, Element] = {}
    anchors: dict[str, Element] = {}
    for number, node in enumerate(root.iter()):
        if number >= maximum_nodes:
            return None, cost
        order[node] = number
        parents.update((child, node) for child in node)
        if node.tag is Comment and node.text is not None and node.text.startswith(prefix):
            if node.text in markers:
                return None, cost
            markers[node.text] = node
        if node.tag == "a" and (identity := node.get("id")) is not None:
            if identity in anchors:
                return None, cost
            anchors[identity] = node
    start, finish = markers.get(f"{prefix}{owner}:b"), markers.get(f"{prefix}{owner}:e")
    if start is None or finish is None or parents[start] is not parents[finish]:
        return None, cost
    unit_parent = parents[start]
    repaired: set[int] = set()
    remove: set[Element] = set()
    for index in nested:
        begin = markers.get(f"{prefix}{index}:b")
        end = markers.get(f"{prefix}{index}:e")
        anchor = anchors.get(f"ref-{index}")
        if begin is None or end is None or anchor is None or index not in references:
            return None, cost
        outer = parents[begin]
        if outer is parents[end]:
            continue  # The ordinary extractor will verify this undisturbed reference.
        if (
            outer.tag != "a"
            or outer.get("href") != "/"
            or parents.get(outer) is not unit_parent
            or parents[end] is not unit_parent
            or parents[anchor] is not unit_parent
            or not order[start] < order[begin] < order[anchor] < order[end] < order[finish]
            or anchor.get("data-footnote-ref") != ""
            or anchor.get("href") != f"#note-{tree.nodes[index].footnote_target}"
            or (anchor.text or "").encode("utf-8") != references[index][2]
            or len(anchor)
            or begin.tail
        ):
            return None, cost
        children = list(outer)
        after = children[children.index(begin) + 1 :]
        if (
            len(after) != 1
            or after[0].tag != "sup"
            or after[0].attrib != {"class": "footnote-ref"}
            or len(after[0])
            or after[0].text
            or after[0].tail
        ):
            return None, cost
        repaired.add(index)
        remove.update((begin, end))
    for parent in {parents[marker] for marker in remove}:
        previous = None
        for child in list(parent):
            if child not in remove:
                previous = child
                continue
            if child.tail:
                if previous is None:
                    parent.text = (parent.text or "") + child.tail
                else:
                    previous.tail = (previous.tail or "") + child.tail
            parent.remove(child)
    visible: set[int] = set()
    try:
        support.extract_rendered_unit_text(
            root,
            prefix,
            {owner: ("p", position)},
            {index: evidence for index, evidence in references.items() if index not in repaired},
            maximum_nodes=1_048_576,
            visible_footnote_references=visible,
        )
    except support.RenderedPhraseEvidenceError:
        return None, cost
    return visible | repaired, cost


@dataclass(frozen=True, slots=True)
class RenderedPhysicalPart:
    """A fragment's byte interval and position within one eligible source run."""

    start: int
    end: int
    line_break: bool
    run_index: int
    run_offset: int

    def position(self, coordinate: int) -> tuple[int, int]:
        """Return the logical boundary at the physical byte coordinate."""
        offset = int(coordinate == self.end) if self.line_break else coordinate - self.start
        return self.run_index, self.run_offset + offset


def ordered_rendered_physical_parts(
    runs: Iterable[tuple[tuple[int, int, bool], ...]],
    *,
    shift: int = 0,
    minimum: int = 0,
) -> list[RenderedPhysicalPart]:
    """Translate disjoint eligible runs into original physical coordinates."""
    parts: list[RenderedPhysicalPart] = []
    for index, run in enumerate(runs):
        offset = 0
        for start, end, line_break in run:
            if not minimum <= start < end:
                raise support.RenderedPhraseEvidenceError("a retained source part has no origin")
            parts.append(
                RenderedPhysicalPart(start + shift, end + shift, line_break, index, offset)
            )
            offset += 1 if line_break else end - start
    parts.sort(key=lambda part: part.start)
    if any(left.end > right.start for left, right in pairwise(parts)):
        raise support.RenderedPhraseEvidenceError("retained source parts have overlapping origins")
    return parts


def shared_rendered_source_runs(
    original: bytes,
    original_parts: Sequence[RenderedPhysicalPart],
    selected_parts: Sequence[RenderedPhysicalPart],
) -> Iterator[bytes]:
    """Join physical overlaps only while both eligible runs remain contiguous."""
    original_index = 0
    previous_end: tuple[tuple[int, int], tuple[int, int]] | None = None
    run = bytearray()
    for right in selected_parts:
        if original_index == len(original_parts):
            break
        if original_parts[original_index].end <= right.start:
            # Both indexes contain sorted disjoint intervals. Jump across
            # omitted source without inspecting unrelated original fragments.
            original_index = bisect_right(
                original_parts, right.start, lo=original_index + 1, key=lambda part: part.end
            )
        while original_index < len(original_parts):
            left = original_parts[original_index]
            if left.start >= right.end:
                break
            start, end = max(left.start, right.start), min(left.end, right.end)
            if left.line_break != right.line_break or (
                left.line_break
                and not (start == left.start == right.start and end == left.end == right.end)
            ):
                raise support.RenderedPhraseEvidenceError(
                    "original and selected line boundaries disagree"
                )
            at = left.position(start), right.position(start)
            if previous_end != at and run:
                yield bytes(run)
                run.clear()
            run.extend(b"\n" if left.line_break else original[start:end])
            previous_end = left.position(end), right.position(end)
            if left.end > right.end:
                break
            original_index += 1
    if run:
        yield bytes(run)


def original_rendered_candidate_rows(
    raw: bytes, origins: PolicySourceOrigins, phrases: tuple[str, ...]
) -> frozenset[int] | None:
    """Find physical rows that could supply a literal component of a phrase."""
    seeds = {
        max(phrase.split("\n"), key=len).encode("utf-8", errors="surrogatepass")
        for phrase in phrases
    }
    # Eligible runs only synthesize LF at verified physical line boundaries.
    # An all-LF phrase cannot use this shortcut. Bound repeated raw scans too.
    if b"" in seeds or (len(raw) + len(origins)) * len(seeds) > 8 * MAXIMUM_INPUT_BYTES:
        return None
    rows: set[int] = set()
    for origin in origins.live_rows():
        body = raw[origin.body_start : origin.body_end]
        if any(seed in body for seed in seeds):
            rows.add(origin.line_number)
    return frozenset(rows)


def claude_original_source_parts(
    runtime: support.RenderedPhraseRuntime,
    tree: support.RenderedNativeTree,
    origins: PolicySourceOrigins,
    phrases: tuple[str, ...],
) -> tuple[list[RenderedPhysicalPart], list[RenderedPhysicalPart]]:
    """Index proved original runs and runs whose HTML placement needs evidence."""
    try:
        context = claude_original_html_context(tree)
    except UnverifiedClaudeHtmlPlacement:
        # Unknown HTML can exclude a candidate, but it cannot add a literal
        # outside verified native source bounds. Preserve independently
        # settled misses and report only surviving unproved candidates.
        context = ClaudeOriginalHtmlContext(None, {}, range(len(tree.nodes)), {}, set())
    candidate_rows = original_rendered_candidate_rows(tree.source_bytes, origins, phrases)
    units = verified_rendered_policy_units(tree, origins, original_candidate_rows=candidate_rows)
    uncertain_range = context.unverified_units
    unverified = set(context.nested_link_units)
    remaining_bytes = 16 * MAXIMUM_INPUT_BYTES
    adjusted = []
    for unit in units:
        owner = unit.node_index
        if context.hidden_after is not None and owner >= context.hidden_after:
            continue
        if (
            owner in context.nested_references
            and owner not in uncertain_range
            and owner not in unverified
        ):
            refs, cost = prove_original_nested_reference_visibility(
                runtime,
                tree,
                owner,
                context.nested_references[owner],
                context.active_spans.get(owner, {}),
                remaining_bytes=remaining_bytes,
            )
            remaining_bytes -= cost
            if refs is None:
                unverified.add(owner)
            else:
                unit = replace(
                    unit,
                    live_footnote_references=tuple(
                        ref for ref in unit.live_footnote_references if ref in refs
                    ),
                )
        if (
            owner in context.active_spans
            and owner not in uncertain_range
            and owner not in unverified
        ):
            unit = apply_claude_original_span_visibility(unit, context.active_spans[owner])
        adjusted.append(unit)
    units = tuple(adjusted)
    visible = {
        ref
        for unit in units
        if unit.node_index not in uncertain_range and unit.node_index not in unverified
        for ref in unit.live_footnote_references
    }
    reached = rendered_reachable_footnotes(tree.nodes, units, visible)
    possible = reached
    if uncertain_range or unverified:
        possible = rendered_reachable_footnotes(
            tree.nodes, units, {ref for unit in units for ref in unit.live_footnote_references}
        )
    definite_runs: list[tuple[tuple[int, int, bool], ...]] = []
    unverified_runs: list[tuple[tuple[int, int, bool], ...]] = []
    for unit in units:
        if unit.footnote_owner not in possible:
            continue
        parts = iter_eligible_rendered_source_run_pieces(tree.source_bytes, origins, unit)
        if (
            unit.node_index in uncertain_range
            or unit.node_index in unverified
            or unit.footnote_owner not in reached
        ):
            unverified_runs.extend(parts)
        else:
            definite_runs.extend(parts)
    return ordered_rendered_physical_parts(definite_runs), ordered_rendered_physical_parts(
        unverified_runs
    )


def match_claude_rendered_phrases(
    runtime: support.RenderedPhraseRuntime,
    access: support.RenderedNativeTreeAccess,
    source: str,
    loaded: support.ClaudeImportSource,
    phrases: tuple[str, ...],
    *,
    maximum_comparison_bytes: int,
    captured_original: PolicySourceOrigins | None = None,
    captured_selected: PolicySourceOrigins | None = None,
) -> tuple[frozenset[str], frozenset[str]]:
    """Pair selected rendered candidates with surviving eligible original source."""
    original_bytes = source.encode("utf-8")
    selected, shift, padding = claude_rendered_phrase_sources(source, loaded)
    projected, header_lines = rendered_phrase_source(source)
    body_start = shift + padding
    blank_prefix = projected[:body_start].removeprefix(b"\xef\xbb\xbf")
    # Equivalent complete leading rows preserve the native body context. A
    # consumed indentation or a boundary in the middle of a row does not.
    same_projected_body = (
        header_lines > 0
        and blank_prefix.endswith(b"\n")
        and blank_prefix.replace(b"\r\n", b"\n").replace(b" ", b"").replace(b"\t", b"")
        == selected[:padding]
        and projected[body_start:] == selected[padding:]
    )
    original_origins = captured_original if not header_lines else None
    if original_origins is None:
        original_origins = read_policy_source_origins(source, excluded_header_lines=header_lines)
    if original_origins.has_ambiguous_html:
        raise support.RenderedPhraseEvidenceError(
            "the original source uses an ambiguous HTML block boundary"
        )
    selected_origins = (
        read_policy_source_origins(loaded.text) if captured_selected is None else captured_selected
    )
    physical_views: tuple[list[RenderedPhysicalPart], list[RenderedPhysicalPart]] | None = None
    last_unit: RenderedPolicyUnitSource | None = None
    shared_runs: tuple[bytes, ...] = ()
    unverified_runs: tuple[bytes, ...] = ()
    unverified_literals: set[bytes] = set()

    def confirms(unit: RenderedPolicyUnitSource, literal: bytes) -> bool:
        nonlocal physical_views, last_unit, shared_runs, unverified_runs
        if physical_views is None:
            with support.open_rendered_native_tree(runtime, access, projected) as original_tree:
                physical_views = claude_original_source_parts(
                    runtime, original_tree, original_origins, phrases
                )
        if last_unit is not unit:
            selected_parts = ordered_rendered_physical_parts(
                iter_eligible_rendered_source_run_pieces(selected, selected_origins, unit),
                shift=shift,
                minimum=padding,
            )
            shared_runs = tuple(
                shared_rendered_source_runs(original_bytes, physical_views[0], selected_parts)
            )
            unverified_runs = tuple(
                shared_rendered_source_runs(original_bytes, physical_views[1], selected_parts)
            )
            last_unit = unit
        if any(literal in run for run in shared_runs):
            return True
        if any(literal in run for run in unverified_runs):
            # The selected candidate already has matching rendered text and
            # eligible source. An identical projected body gives the same
            # rendering context to these aligned original source bytes.
            if same_projected_body:
                return True
            unverified_literals.add(literal)
        return False

    with support.open_rendered_native_tree(runtime, access, selected) as tree:
        units = verified_rendered_policy_units(tree, selected_origins)
        matched = match_verified_rendered_phrases(
            tree,
            selected_origins,
            units,
            phrases,
            "",
            maximum_comparison_bytes=maximum_comparison_bytes,
            confirms_original_source=confirms,
        )
    unverified = frozenset(
        phrase
        for phrase in phrases
        if phrase not in matched
        and phrase.encode("utf-8", errors="surrogatepass") in unverified_literals
    )
    return matched, unverified


def match_verified_rendered_phrases(
    tree: support.RenderedNativeTree,
    origins: Sequence[PolicySourceOrigin],
    units: tuple[RenderedPolicyUnitSource, ...],
    phrases: tuple[str, ...],
    structural_text: str,
    *,
    maximum_comparison_bytes: int = 64 * MAXIMUM_INPUT_BYTES,
    confirms_original_source: Callable[[RenderedPolicyUnitSource, bytes], bool] | None = None,
) -> frozenset[str]:
    """Add literal matches with eligible source and rendered text in one unit.

    The caller verifies the runtime before structural evaluation and supplies
    complete provenance for eligible native units, including inline exclusions.
    A second source view can confirm an already eligible candidate. Every
    selected comparison is charged, and an unconfirmed phrase remains pending.
    """
    found: set[str] = set()
    remaining: dict[str, bytes] = {}
    comparison_bytes = 0
    for phrase in dict.fromkeys(phrases):
        comparison_bytes += 1 + len(structural_text)
        if comparison_bytes > maximum_comparison_bytes:
            raise support.RenderedPhraseEvidenceError(
                "literal phrase matching exceeds its work limit"
            )
        if phrase in structural_text:
            found.add(phrase)
        else:
            # An escaped unpaired surrogate in an existing catalog cannot
            # match the validator's strictly decoded source or rendered text.
            remaining[phrase] = phrase.encode("utf-8", errors="surrogatepass")
    if not remaining:
        return frozenset(found)
    with_footnotes = any(unit.footnote_owner is not None for unit in units)
    possible: set[int | None] = {None}
    if with_footnotes:
        live_references = {
            reference for unit in units for reference in unit.live_footnote_references
        }
        possible = rendered_reachable_footnotes(tree.nodes, units, live_references)
    selected = tuple(unit for unit in units if unit.footnote_owner in possible)
    indices = tuple(unit.node_index for unit in selected)
    authored_html = {
        index: unit.node_index
        for unit in selected
        for index, _start, _end in unit.authored_html_ranges
    }
    visible_references: set[int] = set()
    hidden_boundaries: dict[int, tuple[bool, bool]] = {}
    if with_footnotes or authored_html:
        rendered = support.render_native_unit_text(
            tree,
            indices,
            visible_footnote_references=visible_references,
            authored_html_units=authored_html,
            hidden_html_boundaries=hidden_boundaries,
        )
    else:
        rendered = support.render_native_unit_text(tree, indices)
    reached = (
        rendered_reachable_footnotes(tree.nodes, selected, visible_references)
        if with_footnotes
        else possible
    )
    raw = tree.source_bytes
    for unit in selected:
        if unit.footnote_owner not in reached:
            continue
        if unit.authored_html_ranges:
            unit = mask_rendered_hidden_source(unit, hidden_boundaries)
        # Validate every live unit's provenance, even after the last hit.
        source_runs = eligible_rendered_source_runs(raw, origins, unit)
        if not source_runs:
            continue
        text = rendered[unit.node_index].encode("utf-8")
        comparison_cost = 1 + len(text) + sum(len(run) for run in source_runs)
        matched: list[str] = []
        for phrase, literal in remaining.items():
            comparison_bytes += comparison_cost
            if comparison_bytes > maximum_comparison_bytes:
                raise support.RenderedPhraseEvidenceError(
                    "literal phrase matching exceeds its work limit"
                )
            if (
                literal in text
                and any(literal in run for run in source_runs)
                and (confirms_original_source is None or confirms_original_source(unit, literal))
            ):
                matched.append(phrase)
        for phrase in matched:
            found.add(phrase)
            del remaining[phrase]
    return frozenset(found)


def operative_markdown_lines(text: str) -> list[str]:
    """Return ordinary required-section rows with the authoring metadata boundary."""
    return [row.value or "" for row in iter_policy_source(text, authoring_metadata=True)]


def plain_phrase_heading(value: str) -> str:
    """Return the literal phrase content of a qualified left-margin ATX row."""
    if not value.startswith("#") or not is_policy_heading(value):
        return ""
    if any(character in value for character in "<[]|"):
        return ""
    body = value.lstrip("#").rstrip(" \t")
    before_hashes = body.rstrip("#")
    if before_hashes.endswith((" ", "\t")):
        body = before_hashes
    return body.strip(" \t")


def fill_plain_phrase_run(run: list[PolicySourceRow], output: list[str]) -> None:
    """Supply a whole eligible paragraph run at its original physical rows."""
    if not run or run[0].source.startswith((" ", "\t")):
        return
    accepted: list[str] = []
    for index, row in enumerate(run):
        value = row.value
        if (
            row.mark is not None
            or value is None
            or not value.strip(" \t")
            or any(character in value for character in "<[]|")
            or re.match(r"^(?: {4}| *\t)", row.source)
            or re.match(r"^(?: {4}| *\t| {0,3}>)", value)
            or parse_markdown_fence_open(expand_markdown_tabs(value), MARKDOWN_FENCE_CONTEXT)
            is not None
        ):
            return
        if is_policy_thematic_break(value) or (
            index and re.fullmatch(r" {0,3}(?:=+|-+)[ \t]*", value)
        ):
            # Delimiter rows contain syntax, even when they end a live setext heading.
            accepted.append("")
        elif starts_policy_list(value):
            return
        else:
            accepted.append(value)
    for row, value in zip(run, accepted, strict=True):
        output[row.line_number - 1] = value


def same_retained_phrase_row(original: PolicySourceRow, selected: PolicySourceRow) -> bool:
    """Confirm the selected live columns came from the original physical suffix."""
    offset = len(original.source) - len(selected.source)
    if offset < 0 or not original.source.endswith(selected.source):
        return False
    original_columns = original.kept_columns
    selected_columns = selected.kept_columns
    if original_columns is None:
        if original.value != original.source:
            return False
        original_columns = ((0, len(original.source)),)
    if selected_columns is None:
        if selected.value != selected.source:
            return False
        selected_columns = ((0, len(selected.source)),)
    return (
        tuple(
            (max(start, offset) - offset, end - offset)
            for start, end in original_columns
            if end > offset
        )
        == selected_columns
    )


def required_anchor_inputs(
    text: str,
    *,
    original: str | None = None,
    original_row_offset: int = 0,
    captured_original: PolicySourceOrigins | None = None,
    captured_selected: PolicySourceOrigins | None = None,
    fold_phrase_wrapping: bool = False,
) -> tuple[str, str]:
    """Build distinct heading and structural phrase views from trusted live rows."""
    original_rows: Iterable[PolicySourceRow] | None = None
    if captured_original is not None:
        original_rows = captured_original.anchor_records()
    elif original is not None:
        original_rows = iter_policy_source(
            original, anchor_view=True, capture_origins=True, authoring_metadata=True
        )
    github_rows: dict[int, PolicySourceRow] | None = None
    original_phrases: list[str] = []
    if original_rows is not None:
        github_rows = {}
        _, original_phrase_text = required_anchor_inputs(
            original or "", captured_selected=captured_original
        )
        original_phrases = original_phrase_text.split("\n")
        for row in original_rows:
            if row.mark == "ambiguous_html":
                return "", ""
            if row.mark is None and row.value:
                github_rows[row.line_number - original_row_offset] = row
    selected_rows = (
        iter_policy_source(
            text,
            anchor_view=True,
            capture_origins=github_rows is not None,
            authoring_metadata=True,
        )
        if captured_selected is None
        else captured_selected.anchor_records()
    )
    headings: list[str] = []
    phrases: list[str] = []
    run: list[PolicySourceRow] = []
    selected_live: dict[int, PolicySourceRow] = {}
    plain_paragraphs: list[tuple[int, int]] = []
    for row in selected_rows:
        if row.mark == "ambiguous_html":
            return "", ""
        index = row.line_number - 1
        if index == len(headings):
            headings.append("")
            phrases.append("")
        if github_rows is not None and row.line_number not in github_rows:
            row = replace(row, value=None)
        # Removing an inline comment can leave only its indentation.
        eligible = row.mark is None and bool(row.value and row.value.strip(" \t"))
        if eligible:
            if github_rows is None:
                headings[index] = row.source
            else:
                original_row = github_rows[row.line_number]
                if original_row.boundary == row.boundary and (
                    original_row.source == row.source
                    or (row.boundary == "atx" and original_row.source.lstrip(" ") == row.source)
                ):
                    headings[index] = row.source
                selected_live[index] = row
        if row.boundary is not None or not row.source.strip(" \t"):
            if run:
                fill_plain_phrase_run(run, phrases)
                if fold_phrase_wrapping:
                    plain_paragraphs.append((run[0].line_number - 1, run[-1].line_number))
                run.clear()
            if row.boundary == "atx" and eligible and row.value is not None:
                phrases[index] = plain_phrase_heading(row.value)
        else:
            run.append(row)
    fill_plain_phrase_run(run, phrases)
    if fold_phrase_wrapping and run:
        plain_paragraphs.append((run[0].line_number - 1, run[-1].line_number))
    if github_rows is not None:
        for index, phrase in enumerate(phrases):
            if not phrase:
                continue
            original_index = index + original_row_offset
            witness = (
                original_phrases[original_index]
                if 0 <= original_index < len(original_phrases)
                else ""
            )
            original_row = github_rows[index + 1]
            selected_row = selected_live[index]
            same_row = original_row.source == selected_row.source
            phrase_agrees = witness == phrase if same_row else witness.endswith(phrase)
            if not phrase_agrees or not same_retained_phrase_row(original_row, selected_row):
                phrases[index] = ""
    if fold_phrase_wrapping:
        for first, stop in plain_paragraphs:
            start = first
            for index in range(first, stop + 1):
                if index == stop or not phrases[index]:
                    if start < index:
                        phrases[start:index] = [
                            normalize_policy_paragraph("\n".join(phrases[start:index])),
                            *([""] * (index - start - 1)),
                        ]
                    start = index + 1
        phrases = [normalize_policy_paragraph(phrase) for phrase in phrases]
    return "\n".join(headings), "\n".join(phrases)


def capture_reusable_anchor_origins(text: str) -> PolicySourceOrigins | None:
    """Reuse valid origin rows without imposing native checks on structural hits."""
    try:
        return read_policy_source_origins(text)
    except InstructionContractValidationError:
        # A reached native miss will verify the original and selected inputs
        # in their usual order and report any source integrity error there.
        return None


def claude_list_item(
    source: str, start: int, *, allow_tab: bool, import_scan: bool = True
) -> tuple[int, int] | None:
    """Return the physical content offset and the list's continuation indentation."""
    if not import_scan:
        match = LIST_MARKER_RE.match(source[start:])
        if match is None:
            return None
        width = match.start("rest")
        return start + width, width
    match = CLAUDE_LIST_ITEM_PREFIX.match(source, start)
    if match is not None:
        end = match.end()
        if source.startswith(" ", end):
            content = match.end("marker") + 1
            return content, content - start
        if end < len(source) and not source.startswith("\t", end):
            return end, end - start
    empty = CLAUDE_EMPTY_LIST_ITEM.match(source, start)
    if empty is not None:
        return len(source), empty.end("marker") + 1 - start
    if match is not None:
        return match.end(), match.end() - start
    tab = CLAUDE_TAB_LIST_ITEM.match(source, start) if allow_tab else None
    if tab is not None:
        marker_end = tab.end()
        # Marked expands an initial tab to three spaces in the first item line.
        # Two tabs or a following space leave the content in indented code.
        content = marker_end if source.startswith((" ", "\t"), marker_end + 1) else marker_end + 1
        return content, marker_end - start
    return None


def claude_container_content(line: str, *, allow_tab: bool = False) -> tuple[str, str]:
    """Return a line with Markdown container prefixes blanked and its content."""
    offset = 0
    steps = 0
    while offset < len(line) and steps < MAXIMUM_CLAUDE_CONTAINER_STEPS:
        advanced = False
        _depth, quote_offset = consume_blockquote_prefix(line, start=offset)
        if quote_offset:
            offset += quote_offset
            steps += 1
            advanced = True
            if steps == MAXIMUM_CLAUDE_CONTAINER_STEPS:
                break
        item = claude_list_item(line, offset, allow_tab=allow_tab)
        if item is not None:
            offset, _width = item
            steps += 1
            advanced = True
        if not advanced:
            break
    content = line[offset:]
    return " " * offset + content, content


def claude_block_container_offset(
    line: str, containers: tuple[ClaudeContainerStep, ...]
) -> int | None:
    """Find an explicit block's content without following lazy paragraph continuations."""
    offset = 0
    for kind, width in containers:
        if kind == "quote":
            depth, consumed = consume_blockquote_prefix(line, max_depth=width, start=offset)
            if depth < width:
                return None
            offset += consumed
        elif line.startswith(" " * width, offset):
            offset += width
        elif line[offset:].strip(" \t"):
            return None
        else:
            offset = len(line)
    return offset


def claude_literal_import_line(line: str, offset: int) -> ClaudeImportLine:
    """Preserve the legacy literal reading of source on a block comment's closing line."""
    visible = " " * offset + line[offset:]
    return ClaudeImportLine(source=visible, visible=visible, literal=True)


def claude_comment_end(line: str, start: int, *, after_opener: bool = False) -> int | None:
    """Return the end of a complete comment, including either short closing form."""
    if after_opener:
        if line.startswith("->", start):
            return start + 2
        if line.startswith(">", start):
            return start + 1
    end = line.find("-->", start)
    return None if end == -1 else end + 3


def claude_html_import_line(
    line: str, offset: int, open_comment: str | None
) -> tuple[ClaudeImportLine, str | None]:
    """Keep raw HTML block text and blank comments without shifting source offsets."""
    parts = [" " * offset]
    code_end = len(line)
    cursor = offset
    while cursor < len(line):
        if open_comment is not None:
            opening = cursor
            end = claude_comment_end(line, cursor)
        else:
            opening = line.find("<!--", cursor)
            if opening == -1:
                parts.append(line[cursor:])
                break
            parts.append(line[cursor:opening])
            # Only a row-initial comment in this container can own a literal tail.
            indent = opening - offset
            open_comment = (
                "block" if indent <= 3 and line.startswith(" " * indent, offset) else "inline"
            )
            end = claude_comment_end(line, opening + 4, after_opener=True)
        if end is not None:
            if open_comment == "block":
                code_end = min(code_end, opening)
            open_comment = None
        cursor = len(line) if end is None else end
        parts.append(" " * (cursor - opening))
    return (
        ClaudeImportLine(source=line, visible="".join(parts), html_code_end=code_end),
        open_comment,
    )


def claude_fence_closes(content: str, fence: MarkdownFence) -> bool:
    """Apply the pinned loader's closing suffix rules to a legacy fence."""
    stripped = content.lstrip(" ")
    if not fence.allow_arbitrary_indent and len(content) - len(stripped) > 3:
        return False
    if stripped.count(fence.character, 0, fence.length) != fence.length:
        return False
    # Extra fence markers can mix after the opening width. Only a trailing
    # run of ASCII spaces can follow those markers.
    return not stripped[fence.length :].rstrip(" ").strip("`~")


CLAUDE_HTML_TAG_START = re.compile(r"^</?[a-z][a-z0-9-]*(?=[ >]|/>|$)", re.ASCII)
CLAUDE_META_BLOCK_START = re.compile(r"^ {0,3}</?meta(?=[ >]|/>|$)", re.IGNORECASE | re.ASCII)
CLAUDE_HTML_GENERIC_START = re.compile(
    r"^ {0,3}(?:<(?!script|pre|style|textarea)[a-z][\w-]*(?=[ />]|$)"
    r"|</(?!script|pre|style|textarea)[a-z][\w-]*(?=[ \t>]|$))",
    re.IGNORECASE | re.ASCII,
)
CLAUDE_RAW_TAG_START = re.compile(
    rf"^ {{0,3}}<(pre|script|style|textarea)(?=[{CLAUDE_ECMASCRIPT_SPACE}>]|$)",
    re.IGNORECASE | re.ASCII,
)
CLAUDE_RAW_TAG_ENDS = {
    name: re.compile(f"</{name}>", re.IGNORECASE | re.ASCII)
    for name in ("pre", "script", "style", "textarea")
}
CLAUDE_HTML_ELEMENT_NAME = re.compile(r"^ {0,3}</?([a-z][\w-]*)", re.ASCII | re.IGNORECASE)
CLAUDE_HTML_ELEMENT_CLOSE = re.compile(r"^ {0,3}</([a-z][\w-]*)[ \t]*>", re.ASCII | re.IGNORECASE)


def claude_html_block_end(
    content: str, *, paragraph_can_continue: bool, complete_tag: bool = False
) -> re.Pattern[str] | None:
    """Apply the loader's case-sensitive HTML interruption before fresh block rules."""
    raw = CLAUDE_RAW_TAG_START.match(content)
    if raw is not None:
        if not paragraph_can_continue or content.startswith("<" + raw[1].lower()):
            return CLAUDE_RAW_TAG_ENDS[raw[1].lower()]
        return None
    starts_meta = CLAUDE_META_BLOCK_START.match(content) is not None
    if paragraph_can_continue:
        starts_block_tag = CLAUDE_HTML_TAG_START.match(content) is not None and (
            starts_meta or POLICY_HTML_BLOCK_START.match(content) is not None
        )
        if not starts_block_tag:
            return None
    if starts_meta or (
        CLAUDE_HTML_GENERIC_START.match(content)
        and (
            POLICY_HTML_BLOCK_START.match(content)
            or (complete_tag and POLICY_HTML_COMPLETE_TAG.fullmatch(content))
        )
    ):
        return POLICY_HTML_BLANK_END
    if content.lstrip(" ").startswith(("<!", "<?")):
        return policy_html_block_end(content, paragraph_can_continue=True)
    return None


def claude_lazy_quote_offset(line: str, owner: tuple[ClaudeContainerStep, ...]) -> int | None:
    """Find a noninterrupting row in the quote's parent container."""
    offset = claude_block_container_offset(line, owner[:-1])
    if offset is None:
        return None
    content = line[offset:]
    if content.startswith("<!--") or not claude_import_paragraph_text(
        content, paragraph_active=True
    ):
        return None
    return offset


def claude_html_fence_is_literal(
    following_line: str,
    owner: tuple[ClaudeContainerStep, ...],
    element: str,
    *,
    continued_item: bool,
) -> bool:
    """Recognize an apparent marker immediately followed by the element or item HTML boundary."""
    line = line_body(following_line)
    offset = claude_block_container_offset(line, owner)
    if offset is None:
        return False
    content = line[offset:]
    if continued_item and not content.strip(" \t"):
        return True
    closing = CLAUDE_HTML_ELEMENT_CLOSE.match(content)
    return closing is not None and closing[1].lower() == element


def claude_definition_takes_fence(content: str, next_content: str) -> bool:
    """Recognize a fresh reference whose destination looks like a bare fence."""
    label_end = len(content.rstrip(" ")) - 2
    if label_end < 1 or content[label_end : label_end + 2] != "]:":
        return False
    opening = len(content) - len(content.lstrip(" "))
    return (
        opening <= 3
        and content[opening : opening + 1] == "["
        and markdown_reference_label(content, opening, label_end) is not None
        and re.fullmatch(r"[ \t]*(?:`{3,}|~{3,}) *", next_content) is not None
    )


def claude_import_lines(text: str) -> list[ClaudeImportLine]:
    """Return visible lines with literals blanked and paragraph identities assigned."""
    lines: list[ClaudeImportLine] = []
    comment_owner: tuple[ClaudeContainerStep, ...] | None = None
    comment_in_lazy_quote = False
    quote_owner: tuple[ClaudeContainerStep, ...] | None = None
    list_owner: tuple[ClaudeContainerStep, ...] = ()
    paragraph_owner: tuple[ClaudeContainerStep, ...] | None = None
    tabbed_setext_owner: tuple[ClaudeContainerStep, ...] | None = None
    html_owner: tuple[ClaudeContainerStep, ...] = ()
    html_end: re.Pattern[str] | None = None
    html_comment_open: str | None = None
    html_element = ""
    html_continued_item = False
    raw_fence: MarkdownFence | None = None
    active_fence: MarkdownFence | None = None
    fence_owner: tuple[ClaudeContainerStep, ...] = ()
    physical_lines = markdown_lines(text, keepends=True)
    setext_import_row = -1
    definition_destination = -1
    for row_number, physical_line in enumerate(physical_lines):
        line = line_body(physical_line)
        previous_quote, quote_owner = quote_owner, None
        preceding_tabbed_setext, tabbed_setext_owner = tabbed_setext_owner, None
        if row_number == definition_destination:
            lines.append(ClaudeImportLine(source="", visible=""))
            continue
        if comment_owner is not None:
            offset = claude_block_container_offset(line, comment_owner)
            if offset is None and comment_in_lazy_quote:
                offset = claude_lazy_quote_offset(line, comment_owner)
            if offset is not None:
                if comment_owner and comment_owner[-1][0] == "quote":
                    quote_owner = comment_owner
                closing_end = claude_comment_end(line, offset)
                if closing_end is None:
                    # Read the plain import without opening a new paragraph or block.
                    if row_number == setext_import_row and re.fullmatch(
                        r" {0,3}@[A-Za-z0-9][A-Za-z0-9./-]*[ \t]*", line[offset:]
                    ):
                        lines.append(claude_literal_import_line(line, offset))
                    else:
                        lines.append(ClaudeImportLine(source="", visible=""))
                    continue
                comment_owner = None
                lines.append(claude_literal_import_line(line, closing_end))
                continue
            comment_owner = None
        if html_end is not None:
            offset = claude_block_container_offset(line, html_owner)
            if offset is not None:
                if html_owner and html_owner[-1][0] == "quote":
                    quote_owner = html_owner
                content = line[offset:]
                if closing := html_end.search(content):
                    if raw_fence is not None:
                        offset += closing.end()
                    html_end = None
                    raw_fence = None
                elif html_end in CLAUDE_RAW_TAG_ENDS.values() and not html_comment_open:
                    # An inherited fence hides its rows only within this raw element.
                    if raw_fence is not None:
                        if claude_fence_closes(content, raw_fence):
                            raw_fence = None
                        lines.append(ClaudeImportLine(source="", visible=""))
                        continue
                    raw_fence = parse_markdown_fence_open(content, MARKDOWN_FENCE_CONTEXT)
                    if raw_fence is not None:
                        lines.append(ClaudeImportLine(source="", visible=""))
                        continue
                elif html_end is POLICY_HTML_BLANK_END and not html_comment_open:
                    marker = parse_markdown_fence_open(content, MARKDOWN_FENCE_CONTEXT)
                    if marker is not None:
                        following = row_number + 1
                        if following >= len(physical_lines) or not claude_html_fence_is_literal(
                            physical_lines[following],
                            html_owner,
                            html_element,
                            continued_item=html_continued_item,
                        ):
                            html_end = None
                            active_fence = marker
                            fence_owner = html_owner
                            quote_owner = None
                            lines.append(ClaudeImportLine(source="", visible=""))
                            continue
                html_line, html_comment_open = claude_html_import_line(
                    line, offset, html_comment_open
                )
                lines.append(html_line)
                continue
            html_end = None
            raw_fence = None
        if active_fence is not None:
            fence_offset = claude_block_container_offset(line, fence_owner)
            if fence_offset is not None:
                fence_content = line[fence_offset:]
                if claude_fence_closes(fence_content, active_fence):
                    active_fence = None
                lines.append(ClaudeImportLine(source="", visible=""))
                continue
            active_fence = None
        normalized, content = claude_container_content(line)
        steps, explicit_offset, overflow = claude_import_explicit_container(line)
        if paragraph_owner is None and "\t" in line:
            steps, explicit_offset, overflow = claude_import_explicit_container(
                line, allow_tab=True
            )
            normalized, content = claude_container_content(line, allow_tab=True)
        continuation = (
            claude_continuation_content_offset(line, paragraph_owner, explicit_offset)
            if paragraph_owner is not None and not overflow
            else None
        )
        if continuation is not None and continuation.ordered_marker_is_text:
            offset = continuation.content_offset
            normalized = " " * offset + line[offset:]
            lines.append(ClaudeImportLine(source=line, visible=normalized))
            continue
        list_index = next(
            (index for index in range(len(steps) - 1, -1, -1) if steps[index][0] == "list"), None
        )
        retained_offset = None
        if list_index is not None:
            list_owner = steps[: list_index + 1]
        elif list_owner:
            retained_offset = claude_block_container_offset(line, list_owner)
            if retained_offset is None:
                list_owner = ()
        owner = steps or list_owner
        content_offset = len(line) - len(content)
        if retained_offset is not None and list_owner[: len(steps)] == steps:
            owner = list_owner
            content_offset = retained_offset
            content = line[retained_offset:]
            relative_visible, _ = claude_container_content(content)
            normalized = " " * retained_offset + relative_visible
        if owner and owner[-1][0] == "quote":
            quote_owner = owner
        elif (
            not steps
            and previous_quote
            and claude_lazy_quote_offset(line, previous_quote) is not None
        ):
            quote_owner = previous_quote
        continuing_paragraph = paragraph_owner == owner
        direct_list_text = bool(owner and owner[-1][0] == "list")
        comment_start = re.match(r"^ {0,3}<!--", content)
        inline_comment = (
            continuing_paragraph and not direct_list_text and not content.startswith("<!--")
        )
        if comment_start is not None and not inline_comment:
            paragraph_owner = None
            closing_end = claude_comment_end(content, comment_start.end(), after_opener=True)
            if closing_end is None:
                comment_in_lazy_quote = quote_owner is not None and quote_owner != owner
                comment_owner = quote_owner if comment_in_lazy_quote else owner
                following = row_number + 1
                if (
                    preceding_tabbed_setext == owner
                    and not direct_list_text
                    and not comment_in_lazy_quote
                    and not content.startswith("<!--")
                    and following + 1 < len(physical_lines)
                ):
                    following_line = line_body(physical_lines[following])
                    following_offset = claude_block_container_offset(following_line, owner)
                    if following_offset is not None and not following_line[following_offset:].strip(
                        " \t"
                    ):
                        setext_import_row = following + 1
                lines.append(ClaudeImportLine(source="", visible=""))
                continue
            lines.append(claude_literal_import_line(line, content_offset + closing_end))
            continue
        block_end = None
        if quote_owner is None or quote_owner == owner:
            # Continued item text is tab-expanded by the loader. A marker's
            # first line and ordinary root text retain their original tabs.
            block_content = (
                content.replace("\t", "    ") if retained_offset is not None else content
            )
            block_end = claude_html_block_end(
                block_content,
                paragraph_can_continue=continuing_paragraph and not direct_list_text,
                complete_tag=retained_offset is not None,
            )
        if block_end is not None:
            if block_end.search(content) is None:
                html_owner = owner
                html_end = block_end
                tag = CLAUDE_HTML_ELEMENT_NAME.match(content)
                html_element = tag[1].lower() if tag else ""
                html_continued_item = retained_offset is not None
            paragraph_owner = None
            html_line, html_comment_open = claude_html_import_line(line, content_offset, None)
            lines.append(html_line)
            continue
        following = row_number + 1
        if (
            not continuing_paragraph
            and content.rstrip(" ").endswith("]:")
            and following < len(physical_lines)
        ):
            next_line = line_body(physical_lines[following])
            next_offset = claude_block_container_offset(next_line, owner)
            if next_offset is not None and claude_definition_takes_fence(
                content, next_line[next_offset:]
            ):
                definition_destination = following
                paragraph_owner = None
                lines.append(ClaudeImportLine(source="", visible=""))
                continue
        if direct_list_text and not continuing_paragraph and CLAUDE_INDENTED_CODE.match(content):
            lines.append(ClaudeImportLine(source="", visible=""))
            continue
        active_fence = parse_markdown_fence_open(content, MARKDOWN_FENCE_CONTEXT)
        fence_is_paragraph_text = False
        if active_fence is not None:
            if continuation is not None and continuing_paragraph and not direct_list_text:
                # Quote lexing removes the ending of its last physical row.
                if owner:
                    following = row_number + 1
                    has_ending = following < len(physical_lines) and (
                        claude_block_container_offset(line_body(physical_lines[following]), owner)
                        is not None
                    )
                else:
                    has_ending = len(physical_line) > len(line)
                fence_is_paragraph_text = not has_ending
            if not fence_is_paragraph_text:
                fence_owner = owner
                paragraph_owner = None
                quote_owner = None
                lines.append(ClaudeImportLine(source="", visible=""))
                continue
            active_fence = None
        # A tabbed equals underline only affects the next indented comment.
        if continuing_paragraph and "\t" in content and re.fullmatch(r" {0,3}=+[ \t]+", content):
            tabbed_setext_owner = owner
        if (
            not owner
            and continuation is not None
            and paragraph_owner
            and paragraph_owner[-1][0] == "list"
            and claude_import_paragraph_text(content, paragraph_active=True)
        ):
            # The unindented prose still belongs to the preceding item.
            # A later numbered marker therefore starts an item at the list boundary.
            owner = paragraph_owner
            continuing_paragraph = True
        paragraph_owner = (
            owner
            if fence_is_paragraph_text
            or claude_import_paragraph_text(content, paragraph_active=continuing_paragraph)
            else None
        )
        lines.append(
            ClaudeImportLine(
                source=line,
                visible=normalized,
                fence_is_paragraph_text=fence_is_paragraph_text,
                raw_list_text=direct_list_text,
            )
        )
    return classify_claude_paragraphs(lines)


def claude_paragraph_text(content: str, *, paragraph_active: bool = False) -> bool:
    """Apply the established list, reference, and HTML rules for policy prose."""
    return _claude_paragraph_text(content, paragraph_active=paragraph_active, import_scan=False)


def claude_import_paragraph_text(content: str, *, paragraph_active: bool = False) -> bool:
    """Apply the import reader's list, reference, and HTML paragraph boundaries."""
    return _claude_paragraph_text(content, paragraph_active=paragraph_active, import_scan=True)


def _claude_paragraph_text(content: str, *, paragraph_active: bool, import_scan: bool) -> bool:
    """Return whether content can continue an active Markdown paragraph."""
    if not content.strip(" \t"):
        return False
    starts_list = starts_policy_list(content)
    if import_scan and paragraph_active and starts_list:
        starts_list = CLAUDE_LIST_ITEM_PREFIX.match(content) is not None
    html_end = claude_html_block_end if import_scan else policy_html_block_end
    if (
        is_policy_heading(content)
        or is_policy_thematic_break(content)
        or starts_list
        or parse_markdown_fence_open(content, MARKDOWN_FENCE_CONTEXT) is not None
        or html_end(content, paragraph_can_continue=paragraph_active) is not None
        or (not import_scan and POLICY_HTML_AMBIGUOUS_START.match(content) is not None)
        or re.fullmatch(r" {0,3}(?:=+|-+)[ \t]*", content) is not None
        or (
            (not import_scan or not paragraph_active)
            and re.match(r"^ {0,3}\[[^\]]+\]:", content) is not None
        )
    ):
        return False
    return paragraph_active or CLAUDE_INDENTED_CODE.match(content) is None


ClaudeContainerStep = tuple[str, int]


@dataclass(frozen=True)
class ClaudeContinuation:
    """One active paragraph continuation resolved against its container path."""

    content_offset: int
    ordered_marker_is_text: bool = False


def claude_explicit_container(source: str) -> tuple[tuple[ClaudeContainerStep, ...], int, bool]:
    """Read a policy container using its established list-marker grammar."""
    return _claude_explicit_container(source, allow_tab=False, import_scan=False)


def claude_import_explicit_container(
    source: str, *, allow_tab: bool = False
) -> tuple[tuple[ClaudeContainerStep, ...], int, bool]:
    """Read import containers with the loader's opening-line indentation."""
    return _claude_explicit_container(source, allow_tab=allow_tab, import_scan=True)


def _claude_explicit_container(
    source: str, *, allow_tab: bool, import_scan: bool
) -> tuple[tuple[ClaudeContainerStep, ...], int, bool]:
    """Return the ordered visible container path, content offset, and overflow."""
    steps: list[ClaudeContainerStep] = []
    offset = 0
    while len(steps) < MAXIMUM_CLAUDE_CONTAINER_STEPS:
        quote_depth, quote_offset = consume_blockquote_prefix(source, start=offset)
        if quote_depth:
            steps.append(("quote", quote_depth))
            offset += quote_offset
            continue
        item = claude_list_item(source, offset, allow_tab=allow_tab, import_scan=import_scan)
        if item is not None and not is_policy_thematic_break(source, offset):
            offset, list_indent = item
            steps.append(("list", list_indent))
            continue
        break
    quote_depth, _quote_offset = consume_blockquote_prefix(source, start=offset)
    item = claude_list_item(source, offset, allow_tab=allow_tab, import_scan=import_scan)
    overflow = len(steps) == MAXIMUM_CLAUDE_CONTAINER_STEPS and (
        quote_depth > 0 or (item is not None and not is_policy_thematic_break(source, offset))
    )
    return tuple(steps), offset, overflow


def claude_continuation_content_offset(
    source: str,
    active_steps: tuple[ClaudeContainerStep, ...],
    explicit_prefix_end: int,
) -> ClaudeContinuation | None:
    """Consume explicit or lazily omitted markers for one active container path."""
    offset = 0
    omitted_container_prefix = False
    omitted_list_indentation = False
    explicit_quote = False
    for kind, amount in active_steps:
        if kind == "quote":
            depth, consumed = consume_blockquote_prefix(source, max_depth=amount, start=offset)
            # A quote reached only after omitting its owning list indentation is
            # an ancestor quote that interrupts the old list-item paragraph.
            if consumed and omitted_list_indentation:
                return None
            offset += consumed
            explicit_quote = explicit_quote or (consumed > 0 and not omitted_list_indentation)
            omitted_container_prefix = omitted_container_prefix or depth < amount
            continue
        if source.startswith(" " * amount, offset):
            offset += amount
        else:
            omitted_container_prefix = True
            omitted_list_indentation = True

    # An explicitly reached ancestor quote does not keep an unindented item open.
    if explicit_quote and omitted_list_indentation:
        return None

    # A non-1 marker cannot start a list in a continuing ordinary paragraph.
    # Inside an explicitly indented list leaf, a nested item is a boundary.
    relative_list = CLAUDE_LIST_ITEM_PREFIX.match(source, offset)
    if relative_list is not None and not omitted_container_prefix:
        marker = relative_list.group("marker")
        if marker[0].isdigit() and marker[:-1] != "1":
            if active_steps and active_steps[-1][0] == "list" and not omitted_list_indentation:
                return None
            return ClaudeContinuation(offset, ordered_marker_is_text=True)
    # Any explicit marker left unconsumed starts a different block container.
    return ClaudeContinuation(offset) if offset >= explicit_prefix_end else None


def classify_claude_paragraphs(lines: list[ClaudeImportLine]) -> list[ClaudeImportLine]:
    """Assign bounded paragraph identities from raw list and quote structure.

    The identity is intentionally narrower than a complete CommonMark AST. It
    recognizes the explicit and lazy paragraph continuations that can carry a
    multi-line code span. Other block transitions start a fresh identity, so an
    unmatched delimiter cannot hide a later import across a structural boundary.
    """
    classified: list[ClaudeImportLine] = []
    next_paragraph_id = 0
    active_paragraph_id: int | None = None
    active_steps: tuple[ClaudeContainerStep, ...] = ()
    previous_html = False
    for line in lines:
        source = line.source
        raw_html = line.html_code_end is not None
        if raw_html != previous_html:
            active_paragraph_id = None
            active_steps = ()
        previous_html = raw_html
        if line.literal or not (line.visible if raw_html else source).strip(" \t"):
            classified.append(line)
            active_paragraph_id = None
            active_steps = ()
            continue

        if raw_html:
            explicit_steps, explicit_prefix_end, overflow = claude_explicit_container(source)
            paragraph_text = claude_paragraph_text
        else:
            explicit_steps, explicit_prefix_end, overflow = claude_import_explicit_container(
                source, allow_tab=active_paragraph_id is None
            )
            paragraph_text = claude_import_paragraph_text
        continuation = None
        if active_paragraph_id is not None and not overflow:
            continuation = claude_continuation_content_offset(
                source, active_steps, explicit_prefix_end
            )
        same_container = continuation is not None
        content_offset = continuation.content_offset if continuation else explicit_prefix_end
        content = source[content_offset:]
        can_continue = not overflow and (
            (same_container and line.fence_is_paragraph_text)
            or (continuation is not None and continuation.ordered_marker_is_text)
            or paragraph_text(content, paragraph_active=same_container)
        )
        if same_container and can_continue:
            paragraph_id = active_paragraph_id
        else:
            paragraph_id = next_paragraph_id
            next_paragraph_id += 1
        inherited_list = (
            continuation is not None
            and not continuation.ordered_marker_is_text
            and bool(active_steps and active_steps[-1][0] == "list")
        )
        classified.append(
            replace(
                line,
                paragraph_id=paragraph_id,
                raw_list_text=not raw_html
                and can_continue
                and (line.raw_list_text or inherited_list),
            )
        )

        if same_container and can_continue:
            active_paragraph_id = paragraph_id
        elif can_continue:
            active_paragraph_id = paragraph_id
            active_steps = explicit_steps if not overflow else ()
        else:
            active_paragraph_id = None
            active_steps = ()
    return classified


def claude_inline_html_end(
    text: str,
    start: int,
    html_ends: dict[int, int],
    offsets: list[int],
    lines: list[ClaudeImportLine],
) -> int | None:
    """Recognize a tag or autolink within one physical row or Markdown paragraph."""
    end = html_ends.get(start)
    if end is None:
        autolink = MARKDOWN_ANGLE_AUTOLINK.match(text, start)
        return autolink.end() if autolink is not None else None
    first_row = bisect_right(offsets, start) - 1
    last_row = bisect_right(offsets, end - 1) - 1
    paragraph = lines[first_row].paragraph_id
    if first_row == last_row or (
        paragraph is not None
        and lines[first_row].html_code_end is None
        and paragraph == lines[last_row].paragraph_id
    ):
        return end
    return None


def mask_matched_claude_code_spans(
    lines: list[ClaudeImportLine],
    *,
    include_html: bool = False,
    opaque_spans: list[tuple[int, int]] | None = None,
    raw_list_code_spans: list[tuple[int, int]] | None = None,
) -> list[str]:
    """Blank matched code and optional inline HTML while preserving physical rows."""
    span_ends: dict[tuple[int, int], tuple[int, int]] = {}
    next_runs: dict[tuple[int, int], tuple[int, int]] = {}
    for row in range(len(lines) - 1, -1, -1):
        line = lines[row]
        if line.paragraph_id is None:
            continue
        for run in reversed(list(re.finditer(r"`+", line.visible))):
            width = run.end() - run.start()
            key = (line.paragraph_id, width)
            if key in next_runs:
                span_ends[(row, run.start())] = next_runs[key]
            escaped_key = (line.paragraph_id, width - 1)
            if width > 1 and escaped_key in next_runs:
                span_ends[(row, run.start() + 1)] = next_runs[escaped_key]
            next_runs[key] = (row, run.end())
    offsets: list[int] = []
    total = 0
    for line in lines:
        offsets.append(total)
        total += len(line.visible) + 1
    flat = "\n".join(line.visible for line in lines)
    absolute_ends = {
        offsets[start_row] + start_column: offsets[end_row] + end_column
        for (start_row, start_column), (end_row, end_column) in span_ends.items()
    }
    html_ends = markdown_html_token_ends(flat) if include_html and "<" in flat else {}
    masked = list(flat)
    position = 0
    comment_end: int | None = None
    covered_comment_row = -1
    while position < len(flat):
        if comment_end is not None and position >= comment_end:
            comment_end = None
        if flat[position] == "\\" and position + 1 < len(flat):
            position += 2
            continue
        if include_html and comment_end is None and flat[position] == "<":
            html_end = claude_inline_html_end(flat, position, html_ends, offsets, lines)
            if html_end is not None:
                if opaque_spans is not None:
                    opaque_spans.append((position, html_end))
                if flat.startswith("<!--", position):
                    # Keep the legacy reading of inline comment contents while
                    # supplying a token boundary immediately after the closing delimiter.
                    masked[html_end - 1] = " "
                    comment_end = html_end
                    position += 4
                else:
                    for index in range(position, html_end):
                        if masked[index] != "\n":
                            masked[index] = " "
                    position = html_end
                continue
        if flat[position] != "`":
            position += 1
            continue
        run_end = position + 1
        while run_end < len(flat) and flat[run_end] == "`":
            run_end += 1
        span_end = absolute_ends.get(position)
        if span_end is None or (comment_end is not None and span_end > comment_end):
            position = run_end
            continue
        first_row = bisect_right(offsets, position) - 1
        last_row = bisect_right(offsets, span_end - 1) - 1
        cutoff = lines[first_row].html_code_end
        if (
            cutoff is not None
            and position >= offsets[first_row] + cutoff
            and first_row != covered_comment_row
        ):
            position = run_end
            continue
        last_cutoff = lines[last_row].html_code_end
        if last_cutoff is not None and position < offsets[last_row] + last_cutoff < span_end:
            # This span consumed the apparent comment opener as code. Its row
            # can still contain an independent code span after the closing run.
            covered_comment_row = last_row
        if opaque_spans is not None and comment_end is None:
            opaque_spans.append((position, span_end))
        if (
            raw_list_code_spans is not None
            and comment_end is None
            and lines[first_row].paragraph_id == lines[last_row].paragraph_id
        ):
            raw_list_code_spans.append((position, span_end))
        for index in range(position, span_end):
            if masked[index] != "\n":
                masked[index] = " "
        position = span_end
    return "".join(masked).split("\n")


@dataclass
class ClaudeEmphasisOpener:
    """An unconsumed delimiter run, ordered by its source position."""

    start: int
    end: int
    bucket: tuple[str, bool, int]
    in_target: bool


class ClaudeEmphasisScope:
    """Match emphasis within one paragraph or direct link label."""

    def __init__(self, start: int, end: int, resume: int) -> None:
        self.start = start
        self.end = end
        self.resume = resume
        self.openers: list[ClaudeEmphasisOpener] = []
        self.buckets: dict[tuple[str, bool, int], list[ClaudeEmphasisOpener]] = {}

    def discard_opener(self) -> None:
        opening = self.openers.pop()
        self.buckets[opening.bucket].pop()

    def match_run(
        self,
        source: str,
        start: int,
        end: int,
        visible: list[str],
        pairs: dict[int, int] | None,
        *,
        loader_boundaries: bool,
        target_start: int | None,
        ordinary_target: bool,
    ) -> None:
        """Blank only delimiters consumed by matching opener and closer runs."""
        marker = source[start]
        before = source[start - 1] if start > self.start else " "
        after = source[end] if end < self.end else " "
        before_punctuation = category(before)[0] in "PS"
        after_punctuation = category(after)[0] in "PS"
        before_space = CLAUDE_IMPORT_SPACE.fullmatch(before) is not None
        after_space = CLAUDE_IMPORT_SPACE.fullmatch(after) is not None
        left = not after_space and (not after_punctuation or before_space or before_punctuation)
        right = not before_space and (not before_punctuation or after_space or after_punctuation)
        can_open = left and (marker == "*" or not right or before_punctuation)
        can_close = right and (marker == "*" or not left or after_punctuation)
        if loader_boundaries and ord(before) > 0xFFFF:
            # The loader passes the text token's final UTF-16 unit to its opener
            # check. A lone low surrogate is neither alphanumeric nor punctuation.
            can_open = not (after_space or after_punctuation)
        residue = (end - start) % 3
        if can_close:
            candidates = [
                bucket
                for key, bucket in self.buckets.items()
                if key[0] == marker
                and bucket
                and not ((can_open or key[1]) and (residue + key[2]) == 3)
            ]
            while start < end and candidates:
                opening = max(
                    (bucket[-1] for bucket in candidates if bucket),
                    key=lambda run: run.start,
                    default=None,
                )
                if opening is None:
                    break
                # An unmatched opener inside a closed span cannot match outside it.
                while self.openers[-1] is not opening:
                    self.discard_opener()
                width = min(2, opening.end - opening.start, end - start)
                if pairs is not None:
                    pairs[opening.end - width] = start + width
                # An opener in a filename keeps its spelling even when prose outside
                # that filename supplies the closer. Enclosing markup stays visible as a boundary.
                for offset in range(width):
                    if not opening.in_target:
                        visible[opening.end - 1 - offset] = " "
                    if not ordinary_target and (not opening.in_target or target_start is None):
                        visible[start + offset] = " "
                opening.end -= width
                start += width
                if opening.start == opening.end:
                    self.discard_opener()
        if can_open and start < end:
            key = (marker, can_close, residue)
            opening = ClaudeEmphasisOpener(start, end, key, target_start is not None)
            self.openers.append(opening)
            self.buckets.setdefault(key, []).append(opening)


def mask_claude_emphasis(
    source: str,
    visible: list[str],
    opaque: dict[int, int],
    links: dict[int, tuple[int, int, int]],
    pairs: dict[int, int] | None = None,
    *,
    loader_boundaries: bool = False,
) -> None:
    """Preserve inline scope and exact offsets while blanking paired delimiters."""
    scopes = [ClaudeEmphasisScope(0, len(source), len(source))]
    target_start = None
    inline_boundary = 0
    code_boundary = -1
    position = 0
    while scopes:
        scope = scopes[-1]
        if position >= scope.end:
            position = scopes.pop().resume
            target_start = None
            inline_boundary = position
            continue
        if position in opaque:
            if source[position] == "`":
                code_boundary = opaque[position]
            position = opaque[position]
            target_start = None
            inline_boundary = position
            continue
        if position in links:
            start, end, resume = links[position]
            scopes.append(ClaudeEmphasisScope(start, end, resume))
            position = start
            target_start = None
            inline_boundary = position
            continue
        char = source[position]
        if char == "\\" and position + 1 < scope.end and source[position + 1] in ASCII_PUNCTUATION:
            position += 2
            inline_boundary = position
            continue
        if char not in "*_":
            if not loader_boundaries:
                if char.isspace() or char in "<>\ufeff":
                    target_start = None
                elif (
                    char == "@"
                    and target_start is None
                    and (
                        position == inline_boundary
                        or visible[position - 1].isspace()
                        or source[position - 1] in "*_\ufeff"
                    )
                ):
                    target_start = position + 1
            position += 1
            continue
        end = position + 1
        while end < scope.end and source[end] == char:
            end += 1
        scope.match_run(
            source,
            position,
            end,
            visible,
            pairs,
            loader_boundaries=loader_boundaries,
            target_start=target_start,
            # The inherited reader recognized whitespace and masked code spans.
            # Other inline boundaries can newly expose a target through emphasis.
            ordinary_target=target_start is not None
            and (
                target_start == 1
                or source[target_start - 2].isspace()
                or target_start - 1 == code_boundary
            ),
        )
        if visible[position] == " ":
            target_start = None
            inline_boundary = end
        position = end


def claude_direct_link_spans(text: str, rows: list[str]) -> dict[int, tuple[int, int, int]]:
    """Return the source offsets of direct inline labels and their enclosing tokens."""
    starts: list[int] = []
    offset = 0
    for line in rows:
        starts.append(offset)
        offset += len(line) + 1
    whitespace = [index for index, char in enumerate(text) if ord(char) <= 32 or ord(char) == 127]
    whitespace.append(len(text))
    links: dict[int, tuple[int, int, int]] = {}
    for opening, end, target_start, _target_end in markdown_link_candidates(
        text, starts, whitespace, definition_starts=set(), include_empty_inline=True
    ):
        marker = target_start - 1
        if text[marker] == "<":
            marker -= 1
        while text[marker] in " \t\n":
            marker -= 1
        is_image = markdown_link_opening_is_image(text, opening)
        links[opening - int(is_image)] = (opening + 1, marker - 1, end)
    return links


def claude_inline_visible_rows(
    lines: list[ClaudeImportLine],
    visible_rows: list[str],
    opaque_spans: list[tuple[int, int]],
) -> Iterator[str]:
    """Keep direct labels and emphasis content at their original source positions."""
    offset = 0
    opaque_index = 0
    for paragraph, rows in groupby(
        zip(lines, visible_rows, strict=True), key=lambda row: row[0].paragraph_id
    ):
        paragraph_rows = list(rows)
        visible = [line for _, line in paragraph_rows]
        text = "\n".join(visible)
        start = offset
        offset += len(text) + 1
        opaque: dict[int, int] = {}
        while opaque_index < len(opaque_spans) and opaque_spans[opaque_index][0] < offset:
            opening, end = opaque_spans[opaque_index]
            opaque[opening - start] = end - start
            opaque_index += 1
        if paragraph is None or paragraph_rows[0][0].html_code_end is not None or "@" not in text:
            yield from visible
            continue
        links = claude_direct_link_spans(text, visible) if "](" in text else {}
        source = "\n".join(row.visible for row, _ in paragraph_rows)
        masked = list(text)
        for opening, (label_start, label_end, end) in links.items():
            masked[opening:label_start] = " " * (label_start - opening)
            for index in range(label_end, end):
                if masked[index] != "\n":
                    masked[index] = " "
        if "*" in text or "_" in text:
            mask_claude_emphasis(source, masked, opaque, links)
        yield from "".join(masked).split("\n")


def claude_legacy_import_targets(visible: str, source: str) -> Iterator[tuple[int, str]]:
    """Yield legacy target slices at ordinary and escaped-token boundaries."""
    escaped_boundaries = {
        escape.end()
        for escape in CLAUDE_ESCAPED_PUNCTUATION.finditer(visible)
        if visible.startswith("@", escape.end())
    }
    command_end = 0
    for run in CLAUDE_LEGACY_IMPORT_RUN.finditer(visible):
        start, end = run.span()
        if visible.startswith(">", end):
            continue
        at = visible.find("@", start, end - 1)
        while at != -1:
            if at in escaped_boundaries or (
                at == start
                and (at == 0 or visible[at - 1].isspace() or visible[at - 1] == "\ufeff")
            ):
                if CLAUDE_EXACT_COMMAND.match(source, at + 1) is None:
                    # A Python-only separator is part of a loader command lookalike.
                    # For ordinary legacy paths it retains its inherited boundary.
                    if source[at + 1 : end] in {"claude", "codex"}:
                        if at < command_end:
                            break
                        full = CLAUDE_IMPORT_RUN.match(visible, at + 1)
                        if full is not None:
                            command_end = end = full.end()
                    yield at, source[at + 1 : end]
                break
            at = visible.find("@", at + 1, end - 1)


def claude_legacy_list_targets(
    row: ClaudeImportLine, start: int, code_spans: list[tuple[int, int]]
) -> Iterator[tuple[int, str]]:
    """Recover the raw list reading of code spans using the original coordinates."""
    for match in CLAUDE_RAW_LIST_IMPORT.finditer(row.visible):
        target_start = match.start("target")
        at = target_start - 1
        position = start + at
        index = bisect_right(code_spans, (position, sys.maxsize)) - 1
        if index < 0 or position >= code_spans[index][1]:
            continue
        if CLAUDE_EXACT_COMMAND.match(row.visible, target_start) is not None:
            continue
        raw = match.group("target").partition("#")[0]
        target = raw.replace("\\ ", " ")
        # A closing code delimiter is not part of a legacy filename, even with punctuation after it.
        if (
            target
            and not target.endswith("`")
            and start + target_start + len(raw) < code_spans[index][1]
        ):
            yield at, target


def legacy_claude_imports(path: str, text: str) -> tuple[ActiveClaudeImport, ...]:
    """Return the corrected legacy findings with their exact source spellings."""
    source_lines = markdown_lines(text)
    if not source_lines:
        return ()
    source_rows = claude_import_lines(text)
    opaque_spans: list[tuple[int, int]] = []
    raw_list_code_spans: list[tuple[int, int]] = []
    visible_rows = mask_matched_claude_code_spans(
        source_rows,
        include_html=True,
        opaque_spans=opaque_spans,
        raw_list_code_spans=raw_list_code_spans,
    )
    lines = claude_inline_visible_rows(source_rows, visible_rows, opaque_spans)
    reports: list[ActiveClaudeImport] = []
    offset = 0
    for line_number, (row, visible, source) in enumerate(
        zip(source_rows, lines, source_lines, strict=True), 1
    ):
        targets = list(claude_legacy_import_targets(visible, source))
        if row.raw_list_text and raw_list_code_spans and "@" in row.visible:
            targets.extend(claude_legacy_list_targets(row, offset, raw_list_code_spans))
            targets.sort()
        reports.extend(
            ActiveClaudeImport(path=path, line=line_number, target=target) for _, target in targets
        )
        offset += len(row.visible) + 1
    return tuple(reports)


# The Claude loader port adapts Marked 15.0.6 block and inline rules.
# This release is the tested equivalent reference for the selected GFM-disabled
# loader behavior. The earlier comparison in issue #919 used Marked 15.0.3.
# https://github.com/markedjs/marked/blob/v15.0.6/LICENSE.md

# ## Marked
#
# Copyright (c) 2018+, MarkedJS (https://github.com/markedjs/)
# Copyright (c) 2011-2018, Christopher Jeffrey (https://github.com/chjj/)
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
# THE SOFTWARE.
#
# ## Markdown
#
# Copyright © 2004, John Gruber
# http://daringfireball.net/
# All rights reserved.
#
# Redistribution and use in source and binary forms, with or without modification, are permitted provided that the following conditions are met:
#
# * Redistributions of source code must retain the above copyright notice, this list of conditions and the following disclaimer.
# * Redistributions in binary form must reproduce the above copyright notice, this list of conditions and the following disclaimer in the documentation and/or other materials provided with the distribution.
# * Neither the name “Markdown” nor the names of its contributors may be used to endorse or promote products derived from this software without specific prior written permission.
#
# This software is provided by the copyright holders and contributors “as is” and any express or implied warranties, including, but not limited to, the implied warranties of merchantability and fitness for a particular purpose are disclaimed. In no event shall the copyright owner or contributors be liable for any direct, indirect, incidental, special, exemplary, or consequential damages (including, but not limited to, procurement of substitute goods or services; loss of use, data, or profits; or business interruption) however caused and on any theory of liability, whether in contract, strict liability, or tort (including negligence or otherwise) arising in any way out of the use of this software, even if advised of the possibility of such damage.

MAXIMUM_CLAUDE_MARKDOWN_DEPTH = 64
MAXIMUM_CLAUDE_MARKDOWN_WORK = 16 * MAXIMUM_INPUT_BYTES
CLAUDE_LOADER_LIST_MARKER = re.compile(r"^ {0,3}(?:[-+*]|[0-9]{1,9}[.)])(?=[ \t]|$)")
CLAUDE_LOADER_QUOTE = re.compile(r"^ {0,3}>[ \t]?")
CLAUDE_LOADER_HEADING = re.compile(rf"^ {{0,3}}#{{1,6}}(?=[{CLAUDE_ECMASCRIPT_SPACE}]|$)")
CLAUDE_LOADER_SETEXT = re.compile(r"^ {0,3}(?:=+|-+) *$")
CLAUDE_LOADER_LIST_HTML = re.compile(r"<(?:[a-z].*>|!--)", re.IGNORECASE | re.ASCII)
CLAUDE_LOADER_NONSPACE = re.compile(rf"[^{CLAUDE_ECMASCRIPT_SPACE}]")
CLAUDE_LOADER_ANGLE_AUTOLINK = re.compile(
    rf"<(?:[A-Za-z][A-Za-z0-9+.-]{{1,31}}:[^{CLAUDE_ECMASCRIPT_SPACE}<>\x00-\x1f]*"
    rf"|[A-Za-z0-9.!#$%&'*+/=?_\x60{{|}}~-]+@{CLAUDE_AUTOLINK_DOMAIN}"
    rf"(?:\.{CLAUDE_AUTOLINK_DOMAIN})+(?![-_]))>"
)
CLAUDE_LOADER_TRIM_SPACE = (
    "\t\n\v\f\r \u00a0\u1680"
    + "".join(map(chr, range(0x2000, 0x200B)))
    + "\u2028\u2029\u202f\u205f\u3000\ufeff"
)
CLAUDE_LOADER_COMMENT_CLOSE = re.compile(r"-->")
CLAUDE_LOADER_TARGET_START = re.compile(r"(?:[A-Za-z0-9._/-]|~/)")
CLAUDE_LOADER_RAW_TARGET = re.compile(rf"(?:[^{CLAUDE_ECMASCRIPT_SPACE}\\]|\\ )+")
CLAUDE_REFERENCE_SPACE = re.compile(rf"[{CLAUDE_ECMASCRIPT_SPACE}]+")
CLAUDE_REFERENCE_LABEL = re.compile(r"(?:\\[^\n\u2028\u2029]|[^\[\]\\])+")


class ClaudeMarkdownLimit(ValueError):
    """The bounded Claude Markdown parser exhausted its depth or work allowance."""


@dataclass
class ClaudeMarkdownBudget:
    """Share the parser's work allowance across block and inline traversal."""

    remaining: int = MAXIMUM_CLAUDE_MARKDOWN_WORK

    def charge(self, units: int) -> None:
        """Fail before spending more than the available work."""
        if units > self.remaining:
            raise ClaudeMarkdownLimit("Claude Markdown work limit exceeded.")
        self.remaining -= units

    def enter(self, depth: int) -> None:
        """Check the shared nesting limit before descending."""
        if depth > MAXIMUM_CLAUDE_MARKDOWN_DEPTH:
            raise ClaudeMarkdownLimit("Claude Markdown recursion limit exceeded.")
        self.charge(1)


def claude_markdown_units(text: str) -> int:
    """Measure source in the UTF-16 code units used by the pinned lexer."""
    if text.isascii():
        return len(text)
    return len(text.encode("utf-16-le", errors="surrogatepass")) // 2


@dataclass(frozen=True)
class ClaudeMarkdownRow:
    """A lexer row with its origin and normalized line-ending state."""

    text: str
    line: int
    terminated: bool

    def with_text(self, text: str) -> ClaudeMarkdownRow:
        """Replace a container prefix without changing where the source came from."""
        return ClaudeMarkdownRow(text, self.line, self.terminated)


@dataclass(frozen=True)
class ClaudeMarkdownBlock:
    """A block leaf relevant to the Claude loader's import traversal."""

    kind: Literal["inline", "paragraph", "item", "html", "code"]
    rows: tuple[ClaudeMarkdownRow, ...]
    depth: int


def claude_markdown_rows(source: str, budget: ClaudeMarkdownBudget) -> list[ClaudeMarkdownRow]:
    """Give Marked its normalized rows while counting only original LF boundaries."""
    budget.charge(claude_markdown_units(source))
    rows: list[ClaudeMarkdownRow] = []
    line = 1
    for raw in markdown_lines(source, keepends=True):
        body = line_body(raw)
        rows.append(ClaudeMarkdownRow(body, line, len(body) != len(raw)))
        line += int(raw.endswith("\n"))
    return rows


def claude_loader_fence(text: str) -> MarkdownFence | None:
    """Read a fence from container-stripped Marked source."""
    opening = support.parse_fence_open_from_content(text, allow_arbitrary_indent=False)
    if opening is None:
        return None
    character, length, info = opening
    return MarkdownFence(
        character=character,
        length=length,
        info=info,
        quote_depth=0,
        list_content_indent=None,
        allow_arbitrary_indent=False,
    )


def claude_loader_interrupts(row: ClaudeMarkdownRow) -> bool:
    """Decide which Marked block starts cut an existing root paragraph."""
    text = row.text
    return (
        not text.strip(" \t")
        or CLAUDE_LOADER_HEADING.match(text) is not None
        or is_policy_thematic_break(text)
        or CLAUDE_LOADER_QUOTE.match(text) is not None
        or re.match(r"^ {0,3}(?:[-+*]|1[.)]) ", text) is not None
        or (row.terminated and claude_loader_fence(text) is not None)
        or text.startswith("<!--")
        or claude_html_block_end(text, paragraph_can_continue=True) is not None
    )


def claude_loader_list_break(text: str, margin: int) -> bool:
    """Match list-specific sibling and interrupting blocks before lazy continuation."""
    indent = len(text) - len(text.lstrip(" "))
    return indent <= margin and (
        text.startswith(("```", "~~~", "#"), indent)
        or CLAUDE_LOADER_LIST_HTML.match(text, indent) is not None
        or CLAUDE_LOADER_LIST_MARKER.match(text) is not None
        or is_policy_thematic_break(text)
    )


def claude_loader_html_end(text: str, budget: ClaudeMarkdownBudget) -> re.Pattern[str] | None:
    """Recognize complete generic tags using the indexed inline token reader."""
    stripped = text.lstrip(" ")
    offset = len(text) - len(stripped)
    if offset > 3 or not stripped.startswith("<"):
        return None
    if stripped.startswith("<!--"):
        return CLAUDE_LOADER_COMMENT_CLOSE
    known = claude_html_block_end(text, paragraph_can_continue=False)
    if known is not None:
        return known
    if CLAUDE_HTML_GENERIC_START.match(text):
        units = claude_markdown_units(text)
        budget.charge(units * max(1, units.bit_length()))
        terminal = markdown_html_token_ends(text).get(offset)
        if terminal is not None and not text[terminal:].strip(" \t"):
            return POLICY_HTML_BLANK_END
    return None


def claude_reference_key(label: str) -> str:
    """Normalize references using Marked's JavaScript whitespace and lowercase rules."""
    return CLAUDE_REFERENCE_SPACE.sub(" ", label.lower())


def claude_reference_end(
    source: str,
    opening: int,
    closing: int,
    closes: dict[int, int],
    references: set[str],
    budget: ClaudeMarkdownBudget,
) -> int | None:
    """Resolve a full, collapsed, or shortcut reference with the loader's label rules."""
    following = closing + 1
    label_start, label_end = opening + 1, closing
    component_end = following
    if source.startswith("[]", following):
        component_end += 2
    elif (reference_end := closes.get(following)) is not None:
        budget.charge(reference_end - following)
        if CLAUDE_REFERENCE_LABEL.fullmatch(source, following + 1, reference_end):
            label_start, label_end = following + 1, reference_end
            component_end = reference_end + 1
    budget.charge(1 + label_end - label_start)
    if CLAUDE_REFERENCE_LABEL.fullmatch(source, label_start, label_end) is None:
        return None
    return (
        component_end if claude_reference_key(source[label_start:label_end]) in references else None
    )


class ClaudeMarkdownBlocks:
    """Port the block decisions used by Marked 15.0.6 in the GFM-off loader."""

    def __init__(self, budget: ClaudeMarkdownBudget) -> None:
        self.budget = budget
        self.references: set[str] = set()

    def scan(
        self, rows: list[ClaudeMarkdownRow], *, depth: int = 0, item: bool = False
    ) -> list[ClaudeMarkdownBlock]:
        """Consume rows in block precedence order with a shared work allowance."""
        self.budget.enter(depth)
        blocks: list[ClaudeMarkdownBlock] = []
        start = 0
        while start < len(rows):
            row = rows[start]
            text = row.text
            self.budget.charge(1 + claude_markdown_units(text))
            end = start + 1
            if not text.strip(" \t"):
                start = end
                continue
            fence = claude_loader_fence(text)
            heading = CLAUDE_LOADER_HEADING.match(text)
            quote = CLAUDE_LOADER_QUOTE.match(text)
            marker = CLAUDE_LOADER_LIST_MARKER.match(text)
            if CLAUDE_INDENTED_CODE.match(text) is not None:
                end = self.indented_code_end(rows, end)
                blocks.append(ClaudeMarkdownBlock("code", (), depth))
            elif fence is not None:
                end = self.fence_end(rows, end, fence)
                blocks.append(ClaudeMarkdownBlock("code", (), depth))
            elif heading is not None:
                label = text[heading.end() :].rstrip(CLAUDE_LOADER_TRIM_SPACE)
                without_hashes = label.rstrip("#")
                if without_hashes.endswith(" "):
                    label = without_hashes.rstrip(" ")
                blocks.append(ClaudeMarkdownBlock("inline", (row.with_text(label),), depth))
            elif is_policy_thematic_break(text):
                pass
            elif quote is not None:
                end, leaves = self.quote(rows, start, depth + 1)
                blocks.extend(leaves)
            elif marker is not None and len(text) != marker.end() + 1:
                end, leaves = self.item(rows, start, marker.end(), depth + 1)
                blocks.extend(leaves)
            elif (html_end := claude_loader_html_end(text, self.budget)) is not None:
                end = self.html_end(rows, start, html_end)
                blocks.append(ClaudeMarkdownBlock("html", tuple(rows[start:end]), depth))
            elif (reference_end := self.definition_end(rows, start)) is not None:
                end = reference_end
            else:
                end, leaf = self.prose(rows, start, item=item, depth=depth)
                blocks.append(leaf)
            start = end
        return blocks

    def indented_code_end(self, rows: list[ClaudeMarkdownRow], start: int) -> int:
        """Advance over an indented-code block and its separating blank lines."""
        for index in range(start, len(rows)):
            text = rows[index].text
            self.budget.charge(1 + claude_markdown_units(text))
            if text.strip(" \t") and CLAUDE_INDENTED_CODE.match(text) is None:
                return index
        return len(rows)

    def fence_end(self, rows: list[ClaudeMarkdownRow], start: int, fence: MarkdownFence) -> int:
        """Advance over the fence and any literal contents."""
        for index in range(start, len(rows)):
            text = rows[index].text
            self.budget.charge(1 + claude_markdown_units(text))
            if claude_fence_closes(text, fence):
                return index + 1
        return len(rows)

    def html_end(self, rows: list[ClaudeMarkdownRow], start: int, closing: re.Pattern[str]) -> int:
        """Keep original HTML rows for the separate loader comment traversal."""
        for index in range(start, len(rows)):
            text = rows[index].text
            self.budget.charge(1 + claude_markdown_units(text))
            if index == start and closing is CLAUDE_LOADER_COMMENT_CLOSE:
                opening = text.lstrip(" ")
                if opening.startswith(("<!-->", "<!--->")):
                    return index + 1
            if closing.search(text) is not None:
                return index + 1
        return len(rows)

    def definition_end(self, rows: list[ClaudeMarkdownRow], start: int) -> int | None:
        """Register a standalone reference declaration and return its next row."""
        text = rows[start].text
        column = len(text) - len(text.lstrip(" "))
        if column > 3 or not text.startswith("[", column):
            return None
        label_end = self.definition_label(rows, start, column + 1)
        if label_end is None:
            return None
        label, row, column = label_end
        text = rows[row].text
        while column < len(text) and text[column] == " ":
            column += 1
        if column == len(text) and row + 1 < len(rows):
            row += 1
            text = rows[row].text
            self.budget.charge(1 + claude_markdown_units(text))
            column = len(text) - len(text.lstrip(" \t"))
        if column == len(text) or CLAUDE_IMPORT_SPACE.match(text, column):
            return None
        if text[column] == "<":
            destination_end = text.find(">", column + 1) + 1
            if not destination_end:
                return None
        else:
            whitespace = CLAUDE_IMPORT_SPACE.search(text, column)
            destination_end = whitespace.start() if whitespace else len(text)
        end = self.definition_suffix(rows, row, destination_end)
        if end is None:
            return None
        self.references.add(label)
        return end

    def definition_label(
        self, rows: list[ClaudeMarkdownRow], start: int, column: int
    ) -> tuple[str, int, int] | None:
        """Find a declaration's closing bracket across its original mapped rows."""
        pieces: list[str] = []
        for row in range(start, len(rows)):
            text = rows[row].text
            self.budget.charge(1 + claude_markdown_units(text))
            cursor = column
            while cursor < len(text):
                char = text[cursor]
                if char == "[":
                    return None
                if char == "]":
                    if not text.startswith(":", cursor + 1):
                        return None
                    pieces.append(text[column:cursor])
                    raw = "\n".join(pieces)
                    if CLAUDE_LOADER_NONSPACE.search(raw) is None:
                        return None
                    return claude_reference_key(raw), row, cursor + 2
                if char == "\\":
                    cursor += 1
                    if cursor == len(text) or text[cursor] in "\u2028\u2029":
                        return None
                cursor += 1
            pieces.append(text[column:])
            column = 0
        return None

    def definition_suffix(self, rows: list[ClaudeMarkdownRow], row: int, column: int) -> int | None:
        """Consume an optional title without hiding an invalid following row."""
        text = rows[row].text
        stripped = text[column:].lstrip(" ")
        if stripped:
            if len(stripped) == len(text) - column:
                return None
            return self.definition_title(rows, row, len(text) - len(stripped))
        if row + 1 < len(rows):
            next_text = rows[row + 1].text
            self.budget.charge(1 + claude_markdown_units(next_text))
            position = len(next_text) - len(next_text.lstrip(" \t"))
            end = self.definition_title(rows, row + 1, position)
            if end is not None:
                return end
        return row + 1

    def definition_title(
        self, rows: list[ClaudeMarkdownRow], start: int, position: int
    ) -> int | None:
        """Consume a quoted or parenthesized reference title across LF boundaries."""
        opening = rows[start].text[position : position + 1]
        if opening not in ('"', "'", "("):
            return None
        closing = ")" if opening == "(" else opening
        position += 1
        for row in range(start, len(rows)):
            text = rows[row].text
            self.budget.charge(1 + claude_markdown_units(text))
            while position < len(text):
                char = text[position]
                if opening == "(" and char == "(":
                    return None
                if char == closing:
                    return row + 1 if not text[position + 1 :].strip(" ") else None
                if opening != "(" and char == "\\" and text.startswith(closing, position + 1):
                    position += 1
                position += 1
            position = 0
        return None

    def quote(
        self, rows: list[ClaudeMarkdownRow], start: int, depth: int
    ) -> tuple[int, list[ClaudeMarkdownBlock]]:
        """Scan a quoted chunk as top-level prose, with source origins retained."""
        content: list[ClaudeMarkdownRow] = []
        leaves: list[ClaudeMarkdownBlock] = []
        end = start
        explicit = False
        while end < len(rows):
            row = rows[end]
            self.budget.charge(1 + claude_markdown_units(row.text))
            prefix = CLAUDE_LOADER_QUOTE.match(row.text)
            if prefix is None and claude_loader_interrupts(row):
                break
            if prefix is None:
                if explicit:
                    self.append_quote_chunk(leaves, content, depth)
                    if (leaves and leaves[-1].kind == "code") or not content[-1].text.strip(" \t"):
                        return end, leaves
                    content = []
                    explicit = False
                if CLAUDE_LOADER_SETEXT.match(row.text):
                    row = row.with_text("    " + row.text.lstrip(" "))
                content.append(row)
            else:
                content.append(row.with_text(row.text[prefix.end() :]))
                explicit = True
            end += 1
        self.append_quote_chunk(leaves, content, depth)
        return end, leaves

    def append_quote_chunk(
        self, leaves: list[ClaudeMarkdownBlock], content: list[ClaudeMarkdownRow], depth: int
    ) -> None:
        """Parse an explicit/lazy quote chunk and merge adjacent paragraph tokens."""
        if content:
            content[-1] = replace(content[-1], terminated=False)
        parsed = self.scan(content, depth=depth)
        if (
            leaves
            and parsed
            and leaves[-1].kind == parsed[0].kind == "paragraph"
            and leaves[-1].depth == parsed[0].depth == depth
        ):
            before, after = leaves[-1].rows, parsed[0].rows
            self.budget.charge(len(before) + len(after))
            leaves[-1] = ClaudeMarkdownBlock("paragraph", before + after, depth)
            leaves.extend(parsed[1:])
        else:
            leaves.extend(parsed)

    def item(
        self, rows: list[ClaudeMarkdownRow], start: int, marker_end: int, depth: int
    ) -> tuple[int, list[ClaudeMarkdownBlock]]:
        """Re-align a list item's first row and admit subsequent explicit or lazy rows."""
        first = rows[start]
        suffix = first.text[marker_end:]
        spaces = len(suffix) - len(suffix.lstrip(" "))
        tabs = len(suffix) - len(suffix.lstrip("\t"))
        first_content = " " * (3 * tabs) + suffix[tabs:]
        blank = CLAUDE_LOADER_NONSPACE.search(first_content) is None
        indent = 1 if blank or spaces > 4 else spaces
        margin = marker_end + indent
        previous = first_content[indent:] if not blank else ""
        content = [first.with_text(previous)]
        end = start + 1
        while end < len(rows):
            row = rows[end]
            text = row.text
            self.budget.charge(1 + 4 * claude_markdown_units(text))
            if claude_loader_list_break(text, min(3, margin - 1)):
                break
            empty = CLAUDE_LOADER_NONSPACE.search(text) is None
            expanded = text.replace("\t", "    ")
            if expanded.startswith(" " * margin) or empty:
                content.append(row.with_text(expanded[margin:]))
            elif (
                blank
                or CLAUDE_INDENTED_CODE.match(previous.replace("\t", "    ")) is not None
                or claude_loader_list_break(previous, min(3, margin - 1))
            ):
                break
            else:
                content.append(row)
            previous = expanded[margin:]
            if empty:
                if blank and end == start + 1:
                    end += 1
                    break
                blank = True
            end += 1
        while content and CLAUDE_LOADER_NONSPACE.search(content[-1].text) is None:
            content.pop()
        if content:
            tail = content[-1]
            content[-1] = ClaudeMarkdownRow(
                tail.text.rstrip(CLAUDE_LOADER_TRIM_SPACE), tail.line, False
            )
        return end, self.scan(content, depth=depth, item=True)

    def prose(
        self, rows: list[ClaudeMarkdownRow], start: int, *, item: bool, depth: int
    ) -> tuple[int, ClaudeMarkdownBlock]:
        """Collect paragraph text or the distinct raw text token inside an item."""
        end = start + 1
        while end < len(rows):
            row = rows[end]
            self.budget.charge(1 + claude_markdown_units(row.text))
            if CLAUDE_LOADER_SETEXT.match(row.text):
                return end + 1, ClaudeMarkdownBlock("inline", tuple(rows[start:end]), depth)
            if claude_loader_interrupts(row):
                break
            if item and (
                claude_loader_fence(row.text) is not None
                or CLAUDE_LOADER_LIST_MARKER.match(row.text) is not None
                or claude_loader_html_end(row.text, self.budget) is not None
            ):
                break
            end += 1
        return end, ClaudeMarkdownBlock(
            "item" if item else "paragraph", tuple(rows[start:end]), depth
        )


def claude_loader_blocks(
    loaded_text: str, budget: ClaudeMarkdownBudget
) -> tuple[list[ClaudeMarkdownBlock], set[str]]:
    """Return the bounded Marked block leaves from loader-preprocessed source."""
    parser = ClaudeMarkdownBlocks(budget)
    leaves = parser.scan(claude_markdown_rows(loaded_text, budget))
    return leaves, parser.references


def claude_loader_text_candidates(
    source: str, offsets: list[int], rows: tuple[ClaudeMarkdownRow, ...], start: int, end: int
) -> Iterator[tuple[int, str]]:
    """Read raw target spellings from one contiguous token text span."""
    # The regex's start anchor is relative to a string, not to its search start.
    if 0 < start < end and source[start] == "@":
        initial = CLAUDE_LOADER_RAW_TARGET.match(source, start + 1, end)
        if initial is not None:
            row = rows[bisect_right(offsets, start) - 1]
            yield row.line, initial.group()
    for match in CLAUDE_RAW_LIST_IMPORT.finditer(source, start, end):
        offset = match.start("target") - 1
        row = rows[bisect_right(offsets, offset) - 1]
        yield row.line, match.group("target")


def claude_inline_candidates(
    source: str,
    offsets: list[int],
    rows: tuple[ClaudeMarkdownRow, ...],
    references: set[str],
    budget: ClaudeMarkdownBudget,
    depth: int,
) -> Iterator[tuple[int, str]]:
    """Read token text while skipping code, escapes, HTML tags and image labels."""
    units = claude_markdown_units(source)
    budget.charge(units * max(1, units.bit_length()))
    code_ends = markdown_code_span_ends(source)
    html_ends = markdown_html_token_ends(source, loader_inline=True) if "<" in source else {}
    link_openings = source.count("](")
    if link_openings:
        # Malformed destinations can re-examine a suffix from multiple labels.
        budget.charge(units * link_openings)
        links = claude_direct_link_spans(source, [row.text for row in rows])
    else:
        links = {}
    if references and "[" in source:
        bracket_pairs, _ = markdown_delimiter_pairs(source)
        closes = dict(bracket_pairs)
        for opening, closing in bracket_pairs:
            image = markdown_link_opening_is_image(source, opening)
            token_start = opening - int(image)
            if token_start not in links:
                reference_end = claude_reference_end(
                    source, opening, closing, closes, references, budget
                )
                if reference_end is not None:
                    links[token_start] = (opening + 1, closing, reference_end)
    opaque: dict[int, int] = {}
    for pos, char in enumerate(source):
        if char == "`" and pos in code_ends:
            opaque[pos] = code_ends[pos]
        elif char == "<":
            if pos in html_ends:
                opaque[pos] = html_ends[pos]
            elif (autolink := CLAUDE_LOADER_ANGLE_AUTOLINK.match(source, pos)) is not None:
                opaque[pos] = autolink.end()
        elif (
            char == "\\"
            and source[pos + 1 : pos + 2] in ASCII_PUNCTUATION
            and pos + 1 < len(source)
        ):
            opaque[pos] = pos + 2
    visible = list(source)
    emphasis_pairs: dict[int, int] = {}
    if "*" in source or "_" in source:
        mask_claude_emphasis(source, visible, opaque, links, emphasis_pairs, loader_boundaries=True)
    scopes = [(len(source), len(source))]
    emphasis: list[int] = []
    pos = start = 0
    while scopes:
        while emphasis and pos >= emphasis[-1]:
            emphasis.pop()
        end, resume = scopes[-1]
        if pos >= end:
            yield from claude_loader_text_candidates(source, offsets, rows, start, end)
            scopes.pop()
            pos = start = resume
            continue
        token_end = opaque.get(pos)
        label = links.get(pos)
        if token_end is not None and token_end <= end:
            yield from claude_loader_text_candidates(source, offsets, rows, start, pos)
            pos = start = token_end
        elif label is not None and label[2] <= end:
            yield from claude_loader_text_candidates(source, offsets, rows, start, pos)
            if source[pos] == "!":
                pos = start = label[2]
            else:
                budget.enter(depth + len(scopes) + len(emphasis))
                scopes.append((label[1], label[2]))
                pos = start = label[0]
        elif visible[pos] != source[pos]:
            yield from claude_loader_text_candidates(source, offsets, rows, start, pos)
            if (emphasis_end := emphasis_pairs.get(pos)) is not None:
                emphasis.append(emphasis_end)
                budget.enter(depth + len(scopes) - 1 + len(emphasis))
            pos += 1
            start = pos
        else:
            pos += 1


def claude_html_candidates(
    source: str,
    offsets: list[int],
    rows: tuple[ClaudeMarkdownRow, ...],
    budget: ClaudeMarkdownBudget,
) -> Iterator[tuple[int, str]]:
    """Remove complete comments from a reached raw comment block before reading text."""
    if not source.lstrip(CLAUDE_LOADER_TRIM_SPACE).startswith("<!--") or "-->" not in source:
        return
    pieces: list[str] = []
    source_starts: list[int] = []
    visible_starts: list[int] = []
    start = visible_size = 0
    while start < len(source):
        opening = source.find("<!--", start)
        closing = source.find("-->", opening + 4) if opening != -1 else -1
        end = opening if closing != -1 else len(source)
        if end > start:
            pieces.append(source[start:end])
            source_starts.append(start)
            visible_starts.append(visible_size)
            visible_size += end - start
        start = closing + 3 if closing != -1 else len(source)
    budget.charge(visible_size * max(1, len(visible_starts).bit_length()))
    for match in CLAUDE_RAW_LIST_IMPORT.finditer("".join(pieces)):
        offset = match.start("target") - 1
        part = bisect_right(visible_starts, offset) - 1
        origin = source_starts[part] + offset - visible_starts[part]
        yield rows[bisect_right(offsets, origin) - 1].line, match.group("target")


def claude_port_candidates(
    loaded_text: str, budget: ClaudeMarkdownBudget
) -> Iterator[tuple[int, str]]:
    """Follow Marked block and inline token traversal before repository target filtering."""
    blocks, references = claude_loader_blocks(loaded_text, budget)
    for block in blocks:
        if block.kind == "code":
            continue
        rows = block.rows
        units = sum(1 + claude_markdown_units(row.text) for row in rows)
        budget.charge(units)
        source = "\n".join(row.text for row in rows)
        if "@" not in source:
            continue
        offsets: list[int] = []
        offset = 0
        for row in rows:
            offsets.append(offset)
            offset += len(row.text) + 1
        if block.kind == "html":
            yield from claude_html_candidates(source, offsets, rows, budget)
            continue
        if block.kind == "item":
            yield from claude_loader_text_candidates(source, offsets, rows, 0, len(source))
        yield from claude_inline_candidates(source, offsets, rows, references, budget, block.depth)


def claude_port_target(raw: str) -> str | None:
    """Apply local exact-command rules and the loader's target spelling rules."""
    if raw in {"claude", "codex"}:
        return None
    target = raw.partition("#")[0].replace("\\ ", " ")
    if (
        not target
        or target == "/"
        or target.endswith("`")
        or CLAUDE_LOADER_TARGET_START.match(target) is None
    ):
        return None
    return target


def claude_port_imports(
    text: str,
    budget: ClaudeMarkdownBudget | None = None,
    *,
    prepared: support.ClaudeImportSource | None = None,
) -> tuple[tuple[int, str], ...]:
    """Read ordered isolated port findings and propagate the named limit error."""
    allowance = budget if budget is not None else ClaudeMarkdownBudget()
    source = prepared if prepared is not None else support.prepare_claude_import_source(text)
    return tuple(
        dict.fromkeys(
            (line, target)
            for line, raw in claude_port_candidates(source.text, allowance)
            if (target := claude_port_target(raw)) is not None
        )
    )


def claude_port_imports_or_fallback(
    text: str,
    *,
    prepared: support.ClaudeImportSource | None = None,
    on_limit: Callable[[str], None] | None = None,
) -> tuple[tuple[int, str], ...]:
    """Scan physical lines and report the limit reason when the lexer cannot finish."""
    try:
        return claude_port_imports(text, prepared=prepared)
    except ClaudeMarkdownLimit as limit:
        logging.getLogger(__name__).debug("%s Using the conservative line scan.", limit)
        if on_limit is not None:
            on_limit(str(limit))
        return tuple(
            dict.fromkeys(
                (line, target)
                for line, row in enumerate(text.split("\n"), 1)
                for match in CLAUDE_RAW_LIST_IMPORT.finditer(row)
                if (target := claude_port_target(match.group("target"))) is not None
            )
        )


def active_claude_imports(
    path: str, text: str, *, on_limit: Callable[[str], None] | None = None
) -> tuple[ActiveClaudeImport, ...]:
    """Keep legacy findings and add loader findings to previously unreported rows."""
    if "@" not in text:
        return ()
    legacy = legacy_claude_imports(path, text)
    return combine_claude_imports(
        path, text, legacy, loaded=claude_port_imports_or_fallback(text, on_limit=on_limit)
    )


def combine_claude_imports(
    path: str,
    text: str,
    legacy: tuple[ActiveClaudeImport, ...],
    *,
    loaded: tuple[tuple[int, str], ...],
) -> tuple[ActiveClaudeImport, ...]:
    """Combine independently reached import scans by their original physical rows."""
    # Both readings report physical LF coordinates while legacy target
    # spellings continue to take precedence.
    if legacy and re.search(r"\r(?!\n)", text):
        coordinates = claude_markdown_rows(text, ClaudeMarkdownBudget())
        legacy = tuple(
            replace(finding, line=coordinates[finding.line - 1].line) for finding in legacy
        )
    legacy_lines = {finding.line for finding in legacy}
    added = (
        ActiveClaudeImport(path, line, target)
        for line, target in loaded
        if line not in legacy_lines
    )
    return tuple(sorted([*legacy, *added], key=lambda finding: finding.line))


def sanitized_git_environment() -> dict[str, str]:
    """Return an environment without caller-controlled Git repository selectors."""
    exact_keys = {
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_CEILING_DIRECTORIES",
        "GIT_COMMON_DIR",
        "GIT_CONFIG",
        "GIT_DIR",
        "GIT_DISCOVERY_ACROSS_FILESYSTEM",
        "GIT_EXEC_PATH",
        "GIT_INDEX_FILE",
        "GIT_LITERAL_PATHSPECS",
        "GIT_GLOB_PATHSPECS",
        "GIT_NOGLOB_PATHSPECS",
        "GIT_ICASE_PATHSPECS",
        "GIT_NAMESPACE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_PREFIX",
        "GIT_WORK_TREE",
    }
    environment = {
        key: value
        for key, value in os.environ.items()
        if key.upper() not in exact_keys and not key.upper().startswith("GIT_CONFIG_")
    }
    environment["GIT_CONFIG_GLOBAL"] = os.devnull
    environment["GIT_CONFIG_NOSYSTEM"] = "1"
    environment["GIT_CONFIG_SYSTEM"] = os.devnull
    environment["GIT_OPTIONAL_LOCKS"] = "0"
    environment["GIT_PAGER"] = "cat"
    return environment


def os_error_diagnostic(error: OSError) -> str:
    """Return an actionable OSError cause without either filename field."""
    return f"{type(error).__name__}: {error.strerror or 'I/O error'}"


class _BoundedProcessCaptureError(RuntimeError):
    """Keep bounded partial evidence separate from an actual command result."""

    def __init__(
        self,
        kind: str,
        stdout: bytes,
        stderr: bytes,
        returncode: int | None,
        worker_errors: tuple[tuple[str, Exception | None], ...] = (),
        cleanup_errors: list[Exception] | None = None,
    ) -> None:
        super().__init__(f"Bounded process capture failed: {kind}.")
        self.kind = kind
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode
        self.worker_errors = worker_errors
        self.cleanup_errors = cleanup_errors if cleanup_errors is not None else []


def _run_bounded_process(
    command: list[str],
    *,
    environment: Mapping[str, str],
    timeout: float,
    output_limit: int,
    stdin: int | None = None,
    receive_stdout: Callable[[bytes], None] | None = None,
    cleanup_timeout: float = 2.0,
) -> subprocess.CompletedProcess[bytes]:
    """Capture binary streams with one deadline and explicit caller policy.

    Each retained stream is capped independently. A stdout consumer owns its
    own size limit and receives bytes without retaining a second copy here.
    Success requires a real exit status, positive byte EOF and successful
    reader-owned close on both pipes. After failure or cancellation, stop and
    reap the direct child and join readers within a separate finite cleanup
    budget. A descendant can retain a pipe beyond that budget; its daemon
    reader retains ownership, and this function reports incomplete collection.
    Reader and coordinator atomically claim closure ownership. Cleanup may
    reclaim an unclaimed pipe; a later target then returns without using it.
    Never synchronously close a pipe already claimed by its reader.
    """
    if (
        not isfinite(timeout)
        or timeout <= 0
        or not isfinite(cleanup_timeout)
        or cleanup_timeout <= 0
        or type(output_limit) is not int
        or output_limit < 1
    ):
        raise ValueError("Capture deadlines and output limit must be positive and finite.")
    deadline = time.monotonic() + timeout
    process = subprocess.Popen(
        command,
        env=environment,
        stdin=stdin,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    stdout = bytearray()
    stderr = bytearray()
    lock = threading.Lock()
    errors: list[tuple[str, Exception | None]] = []
    cleanup_errors: list[Exception] = []
    complete = [False, False]
    owners = ["unclaimed", "unclaimed"]
    attempted: list[tuple[threading.Thread, Any]] = []
    streams = (process.stdout, process.stderr)
    kill_attempted = False
    succeeded = False

    def stop_child() -> None:
        nonlocal kill_attempted
        with lock:
            if kill_attempted:
                return
            kill_attempted = True
        try:
            process.kill()
        except Exception as error:  # noqa: BLE001 - Retain secondary cleanup evidence.
            with lock:
                cleanup_errors.append(error)

    def fail(kind: str) -> _BoundedProcessCaptureError:
        with lock:
            status = process.returncode
            return _BoundedProcessCaptureError(
                kind,
                bytes(stdout),
                bytes(stderr),
                status if type(status) is int else None,
                tuple(errors),
                cleanup_errors,
            )

    def read_stream(index: int, stream: Any, destination: bytearray) -> None:
        with lock:
            if owners[index] != "unclaimed":
                return
            owners[index] = "reader"
        eof = False
        closed = False
        try:
            while True:
                chunk = stream.read(64 * 1024)
                if not isinstance(chunk, bytes):
                    raise TypeError("A binary process stream returned a non-byte value.")
                if chunk == b"":
                    eof = True
                    break
                if index == 0 and receive_stdout is not None:
                    try:
                        receive_stdout(chunk)
                    except Exception as error:  # noqa: BLE001 - Preserve callback failures.
                        with lock:
                            errors.append(("consumer", error))
                        stop_child()
                        return
                    continue
                with lock:
                    remaining = output_limit - len(destination)
                    destination.extend(chunk[:remaining])
                    exceeded = len(chunk) > remaining
                    if exceeded:
                        errors.append(("limit", None))
                if exceeded:
                    stop_child()
                    return
        except Exception as error:  # noqa: BLE001 - Report every ordinary reader failure.
            with lock:
                errors.append(("reader", error))
            stop_child()
        finally:
            try:
                stream.close()
                closed = True
            except Exception as error:  # noqa: BLE001 - Preserve close failures as evidence.
                with lock:
                    errors.append(("reader", error))
                stop_child()
            with lock:
                complete[index] = eof and closed

    try:
        for index, stream in enumerate(streams):
            if stream is None:
                raise fail("setup")
            try:
                thread = threading.Thread(
                    target=read_stream,
                    args=(index, stream, stdout if index == 0 else stderr),
                    daemon=True,
                )
                # A start implementation can raise after starting its worker.
                attempted.append((thread, stream))
                thread.start()
            except Exception as error:
                raise fail("setup") from error
        try:
            status = process.wait(timeout=max(0.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired as error:
            raise fail("timeout") from error
        except Exception as error:
            raise fail("lifecycle") from error
        for thread, _stream in attempted:
            try:
                thread.join(timeout=max(0.0, deadline - time.monotonic()))
            except Exception as error:
                raise fail("lifecycle") from error
        with lock:
            first_error = next(
                (
                    entry
                    for kind in ("consumer", "reader", "limit")
                    for entry in errors
                    if entry[0] == kind
                ),
                None,
            )
            collected = all(complete)
        if any(thread.is_alive() for thread, _stream in attempted):
            raise fail("collection")
        if first_error is not None:
            kind, cause = first_error
            raise fail(kind) from cause
        if not collected:
            raise fail("collection")
        if type(status) is not int:
            raise fail("lifecycle")
        succeeded = True
        return subprocess.CompletedProcess(command, status, bytes(stdout), bytes(stderr))
    finally:
        if not succeeded:
            cleanup_deadline = time.monotonic() + cleanup_timeout
            if process.returncode is None:
                stop_child()
                try:
                    process.wait(timeout=max(0.0, cleanup_deadline - time.monotonic()))
                except Exception as error:  # noqa: BLE001 - Preserve the primary failure.
                    with lock:
                        cleanup_errors.append(error)
            for thread, _stream in attempted:
                try:
                    thread.join(timeout=max(0.0, cleanup_deadline - time.monotonic()))
                except Exception as error:  # noqa: BLE001 - Partial startup can make join fail.
                    with lock:
                        cleanup_errors.append(error)
            for index, stream in enumerate(streams):
                with lock:
                    reclaim = owners[index] == "unclaimed"
                    if reclaim:
                        owners[index] = "coordinator"
                if stream is not None and reclaim:
                    try:
                        stream.close()
                    except Exception as error:  # noqa: BLE001 - Preserve the primary failure.
                        with lock:
                            cleanup_errors.append(error)


def run_bounded_git(
    repo_root: Path,
    arguments: list[str],
    *,
    allowed_returncodes: tuple[int, ...] = (0,),
    receive_stdout: Callable[[bytes], None] | None = None,
    require_empty_stderr: bool = False,
    include_stderr_diagnostic: bool = True,
) -> bytes:
    """Run a shell-free, bounded Git query rooted at repo_root.

    Return captured stdout bytes, or b"" when receive_stdout consumes each chunk.
    allowed_returncodes selects successful statuses; require_empty_stderr also
    rejects stderr on those statuses. On command failure, include_stderr_diagnostic
    controls only stderr presentation: False skips decoding and omits raw detail
    without suppressing exit-status or strict-stderr failures. For example, a raw
    configuration preflight can omit diagnostic detail while retaining these checks.

    When enabled, decode bounded stderr strictly as UTF-8 and split it with
    str.splitlines(). Strip each resulting line, discard empty lines, and join
    retained lines in order with " | ". The detail budget is 500 Unicode code
    points, including the " [...]" marker when truncated. Truncation retains
    leading detail and can omit later text, including cause and remedy lines.
    The exception message prefix is outside this detail budget. Diagnostic
    content is not sanitized; the whitespace normalization above still applies.

    Raise GitInventoryCommandError for disallowed statuses or unexpected stderr,
    retaining exit_code and unexpected_stderr. Raise InstructionContractValidationError
    for startup, timeout, stream, size, consumer or enabled-diagnostic decoding
    failures; preserve underlying causes where available.
    """
    try:
        result = _run_bounded_process(
            ["git", "-C", str(repo_root), *arguments],
            environment=sanitized_git_environment(),
            timeout=GIT_TIMEOUT_SECONDS,
            output_limit=MAXIMUM_GIT_OUTPUT_BYTES,
            receive_stdout=receive_stdout,
        )
    except FileNotFoundError as error:
        raise InstructionContractValidationError(
            "Git is required to inspect the selected repository's index. "
            "Install Git and ensure it is on PATH."
        ) from error
    except OSError as error:
        raise InstructionContractValidationError(
            f"Git inventory could not start: {os_error_diagnostic(error)}."
        ) from error

    except _BoundedProcessCaptureError as error:
        messages = {
            "timeout": f"Git inventory timed out after {GIT_TIMEOUT_SECONDS} seconds.",
            "collection": (
                f"Git inventory streams did not close within {GIT_TIMEOUT_SECONDS} seconds."
            ),
            "consumer": "Git inventory path records could not be processed.",
            "limit": "Git inventory output exceeded the one-mebibyte per-stream limit.",
            "reader": "Git inventory output could not be read.",
            "setup": "Git inventory stream readers could not start.",
            "lifecycle": "Git inventory process completion could not be established.",
        }
        message = messages[error.kind]
        if error.kind == "reader" and isinstance(error.__cause__, OSError):
            message = (
                "Git inventory output could not be read: "
                f"{os_error_diagnostic(error.__cause__)}."
            )
        raise InstructionContractValidationError(message) from error.__cause__
    stderr = result.stderr
    if result.returncode not in allowed_returncodes or (require_empty_stderr and stderr):
        detail = ""
        if include_stderr_diagnostic:
            try:
                diagnostic = bytes(stderr).decode("utf-8", errors="strict")
            except UnicodeDecodeError as error:
                raise InstructionContractValidationError(
                    "Git inventory failed and emitted non-UTF-8 diagnostics."
                ) from error
            detail = " | ".join(filter(None, (line.strip() for line in diagnostic.splitlines())))
            if detail:
                limit = 500
                if len(detail) > limit:
                    marker = " [...]"
                    detail = detail[: limit - len(marker)] + marker
        if detail:
            message = f"Git inventory failed: {detail}"
        elif result.returncode in allowed_returncodes:
            message = "Git inventory emitted unexpected diagnostics."
        else:
            message = f"Git inventory failed with exit code {result.returncode}."
        raise GitInventoryCommandError(
            message,
            result.returncode,
            unexpected_stderr=result.returncode in allowed_returncodes,
        )
    return result.stdout


def decode_git_output(output: bytes, purpose: str) -> str:
    """Decode trusted-size Git output or fail closed on malformed bytes."""
    try:
        return output.decode("utf-8", errors="strict")
    except UnicodeDecodeError as error:
        raise InstructionContractValidationError(
            f"Git {purpose} output is not valid UTF-8."
        ) from error


def git_inventory_safe_prefix(repo_root: Path) -> list[str]:
    """Return a verified command-scoped fsmonitor override for inventory at repo_root.

    Strip outer whitespace and recognize bounded, single-line Git version output.
    Use "false" for recognized versions >=2.36 and an empty value for older or
    unrecognized output. Require the exact raw NUL-terminated value in a
    configuration-only preflight using the same root and selected prefix. Return
    the override argument prefix; callers must use it for every inventory query.

    Propagate GitInventoryCommandError or InstructionContractValidationError
    from the version query unchanged, with its default diagnostic policy and
    available causes. Preflight command failures raise GitInventoryCommandError,
    preserving typed status and chaining the original command error while omitting
    raw stderr.
    Other preflight execution failures raise InstructionContractValidationError
    from the original error. A raw-value mismatch raises that type without a cause.

    This verifies Git's reported effective string, not executable integrity or
    the value's semantic handling during a later index read.
    """
    version_output = run_bounded_git(repo_root, ["--version"]).strip()
    match = re.fullmatch(
        rb"git version ([0-9]{1,9})\.([0-9]{1,9})(?:[. \t][^\r\n]*)?", version_output
    )
    modern = match is not None and tuple(map(int, match.groups())) >= (2, 36)
    # Older Git needs an explicitly empty override instead of a Boolean.
    value = "false" if modern else ""
    prefix = ["-c", f"core.fsmonitor={value}"]
    preflight_error = (
        "Git inventory could not verify the command-scoped core.fsmonitor override. "
        "Check the Git executable and repository configuration, or use a current Git release."
    )
    try:
        configured = run_bounded_git(
            repo_root,
            [*prefix, "config", "-z", "--get", "core.fsmonitor"],
            include_stderr_diagnostic=False,
        )
    except GitInventoryCommandError as error:
        raise GitInventoryCommandError(
            f"{preflight_error} {error}",
            error.exit_code,
            unexpected_stderr=error.unexpected_stderr,
        ) from error
    except InstructionContractValidationError as error:
        raise InstructionContractValidationError(f"{preflight_error} {error}") from error

    # Preserve the distinction between a present empty value and no value.
    if configured != value.encode("ascii") + b"\0":
        raise InstructionContractValidationError(preflight_error)
    return prefix


def own_worktree_git_prefix(repo_root: Path) -> list[str] | None:
    """Return safe Git options for this root, or None for an export without its own index."""
    git_marker = repo_root / ".git"
    try:
        marker_status = git_marker.lstat()
    except FileNotFoundError:
        return None
    except OSError as error:
        raise InstructionContractValidationError(
            f"Cannot inspect the repository Git marker: {os_error_diagnostic(error)}."
        ) from error
    if not (stat.S_ISDIR(marker_status.st_mode) or stat.S_ISREG(marker_status.st_mode)):
        raise InstructionContractValidationError(
            "The repository .git marker is neither a directory nor a regular worktree file."
        )

    safe_prefix = git_inventory_safe_prefix(repo_root)
    top_level_output = run_bounded_git(repo_root, [*safe_prefix, "rev-parse", "--show-toplevel"])
    top_level_text = decode_git_output(top_level_output, "top-level discovery").rstrip("\r\n")
    if (
        not top_level_text
        or "\n" in top_level_text
        or "\r" in top_level_text
        or "\0" in top_level_text
    ):
        raise InstructionContractValidationError(
            "Git top-level discovery returned malformed output."
        )
    try:
        observed_top_level = Path(top_level_text).resolve(strict=True)
        expected_top_level = repo_root.resolve(strict=True)
    except OSError as error:
        raise InstructionContractValidationError(
            f"Cannot canonicalize the Git top level: {os_error_diagnostic(error)}."
        ) from error
    if observed_top_level != expected_top_level:
        raise InstructionContractValidationError(
            "The present root .git marker did not resolve to the validation root."
        )
    return safe_prefix


def tracked_claude_local_memory(
    repo_root: Path,
) -> tuple[tuple[TrackedClaudeLocalMemory, ...], bool]:
    """Return matching Git-index paths and whether this root has its own worktree."""
    safe_prefix = own_worktree_git_prefix(repo_root)
    if safe_prefix is None:
        return (), False
    index_output = run_bounded_git(
        repo_root,
        [
            *safe_prefix,
            "ls-files",
            "-z",
            "--cached",
            "--",
            ":(icase)CLAUDE.local.md",
            ":(glob,icase)**/CLAUDE.local.md",
        ],
    )
    if index_output and not index_output.endswith(b"\0"):
        raise InstructionContractValidationError("Git index inventory returned malformed output.")
    inventory = decode_git_output(index_output, "index inventory")
    matches: set[str] = set()
    for path in inventory.split("\0") if inventory else ():
        if not path:
            continue
        parts = path.split("/")
        if any(part in {"", ".", ".."} for part in parts):
            raise InstructionContractValidationError("Git index inventory returned an unsafe path.")
        if parts[-1].casefold() == "claude.local.md":
            matches.add(path)
    return tuple(TrackedClaudeLocalMemory(path=path) for path in sorted(matches)), True


def instruction_spelling_key(name: str) -> str:
    """Compare Git and directory names while preserving the original spelling."""
    return normalize("NFD", normalize("NFD", name).casefold())


def instruction_alias_entry(
    repo_root: Path, directory: Path, part: str, entries: list[Path], *, intermediate: bool
) -> list[Path]:
    """Associate a nonconventional Windows spelling with one checked listed entry."""
    candidate = directory / part
    location = directory.relative_to(repo_root).as_posix()
    try:
        status = candidate.lstat()
    except FileNotFoundError, NotADirectoryError:
        return []
    except OSError as error:
        raise InstructionContractValidationError(
            f"Cannot inspect input directory {location}: {os_error_diagnostic(error)}."
        ) from error
    try:
        if stat.S_ISLNK(status.st_mode) or candidate.is_junction():
            raise InstructionContractValidationError(
                f"Symlinked validator input: {candidate.relative_to(repo_root).as_posix()}."
            )
        if intermediate and not stat.S_ISDIR(status.st_mode):
            return []
        matches = []
        if status.st_ino:
            for entry in entries:
                observed = entry.lstat()
                if (
                    not stat.S_ISLNK(observed.st_mode)
                    and not entry.is_junction()
                    and stat.S_IFMT(observed.st_mode) == stat.S_IFMT(status.st_mode)
                    and os.path.samestat(status, observed)
                ):
                    matches.append(entry)
        if len(matches) == 1:
            current = candidate.lstat()
            observed = matches[0].lstat()
            if (
                current.st_ino
                and os.path.samestat(status, current)
                and os.path.samestat(current, observed)
                and stat.S_IFMT(status.st_mode) == stat.S_IFMT(current.st_mode)
                and stat.S_IFMT(current.st_mode) == stat.S_IFMT(observed.st_mode)
                and not candidate.is_junction()
                and not matches[0].is_junction()
            ):
                return matches
    except OSError as error:
        raise InstructionContractValidationError(
            f"Cannot inspect input directory {location}: {os_error_diagnostic(error)}."
        ) from error
    raise InstructionContractValidationError(
        f"Cannot determine input spelling in {location}: ambiguous or unavailable file identity."
    )


def directory_input_spellings(repo_root: Path, relative: str) -> set[str]:
    """Find normalized component matches without descending through symlinks."""
    directories = [repo_root]
    parts = relative.split("/")
    for index, part in enumerate(parts):
        matches: list[Path] = []
        key = instruction_spelling_key(part)
        for directory in directories:
            try:
                entries = list(directory.iterdir())
                directory_matches: list[Path] = []
                for entry in entries:
                    if instruction_spelling_key(entry.name) != key:
                        continue
                    status = entry.lstat()
                    if stat.S_ISLNK(status.st_mode) or entry.is_junction():
                        location = entry.relative_to(repo_root).as_posix()
                        raise InstructionContractValidationError(
                            f"Symlinked validator input: {location}."
                        )
                    if index == len(parts) - 1 or stat.S_ISDIR(status.st_mode):
                        directory_matches.append(entry)
                if os.name == "nt" and not directory_matches:
                    directory_matches = instruction_alias_entry(
                        repo_root, directory, part, entries, intermediate=index < len(parts) - 1
                    )
                matches.extend(directory_matches)
            except FileNotFoundError, NotADirectoryError:
                continue
            except OSError as error:
                location = directory.relative_to(repo_root).as_posix()
                raise InstructionContractValidationError(
                    f"Cannot list input directory {location}: {os_error_diagnostic(error)}."
                ) from error
        directories = matches
    return {path.relative_to(repo_root).as_posix() for path in directories}


def instruction_ordinary_link_target(target: Path) -> Path:
    """Decode supported Windows link namespaces without resolving repository inputs."""
    value = str(target)
    if os.name == "nt" and value.startswith(("\\\\.\\", "\\??\\")):
        raise InstructionContractValidationError("Unsupported input ancestor link namespace.")
    if os.name == "nt" and value.startswith("\\\\?\\"):
        tail = value[4:]
        if tail[:4].casefold() == "unc\\":
            return Path("\\\\" + tail[4:])
        if len(tail) >= 3 and tail[0].isalpha() and tail[1:3] == ":\\":
            return Path(tail)
        raise InstructionContractValidationError("Unsupported input ancestor link namespace.")
    return target


def instruction_check_input_anchor(path: Path) -> None:
    """Reject partially anchored Windows paths that depend on ambient drive state."""
    if os.name == "nt" and ((path.drive and not path.root) or (path.root and not path.drive)):
        raise InstructionContractValidationError(
            "A validator input path must be relative or fully absolute."
        )


def instruction_external_input_prefix(path: Path) -> Path:
    """Canonicalize only an inspected external Windows prefix, never a reached suffix."""
    try:
        return instruction_ordinary_link_target(path.resolve(strict=True))
    except OSError as error:
        raise InstructionContractValidationError(
            f"Cannot inspect input ancestor: {os_error_diagnostic(error)}."
        ) from error


def instruction_input_raw_suffix(repo_root: Path, path: str) -> str:
    """Expand external ancestors and preserve the checked repository suffix spelling."""
    if "\0" in path:
        raise InstructionContractValidationError(
            "A validator input path contains a NUL character. "
            "Remove the NUL character from the input path."
        )
    requested = Path(path)
    instruction_check_input_anchor(requested)
    requested = instruction_ordinary_link_target(requested)
    candidate = repo_root / requested
    if not requested.is_absolute():
        try:
            Path(os.path.abspath(candidate)).relative_to(repo_root)
        except ValueError as error:
            raise InstructionContractValidationError(
                "A validator input path escapes the repository root. "
                "Choose an input path inside the repository root."
            ) from error
    if not candidate.is_absolute():
        raise InstructionContractValidationError(
            "A validator input path escapes the repository root. "
            "Choose an input path inside the repository root."
        )
    current = Path(candidate.anchor) if requested.is_absolute() else repo_root
    if requested.is_absolute() and os.name == "nt":
        current = instruction_external_input_prefix(current)
    pending = list(candidate.parts[1:] if requested.is_absolute() else requested.parts)
    seen: set[tuple[str, tuple[str, ...]]] = set()
    links = 0
    while True:
        try:
            prefix = current.relative_to(repo_root)
        except ValueError:
            pass
        else:
            suffix = (*prefix.parts, *pending)
            if ".." in suffix:
                raise InstructionContractValidationError(
                    "A validator input path contains parent traversal inside the repository root."
                )
            return Path(*suffix).as_posix()
        if not pending:
            raise InstructionContractValidationError(
                "A validator input path escapes the repository root. "
                "Choose an input path inside the repository root."
            )
        component = pending.pop(0)
        if component == "..":
            current = current.parent
            continue
        selected = current / component
        if selected == repo_root:
            current = selected
            continue
        if not pending:
            raise InstructionContractValidationError(
                "A validator input path escapes the repository root. "
                "Choose an input path inside the repository root."
            )
        try:
            status = selected.lstat()
            if stat.S_ISLNK(status.st_mode) or selected.is_junction():
                if links == 40:
                    raise InstructionContractValidationError(
                        "Input ancestor aliases exceed the supported link limit."
                    )
                links += 1
                target = instruction_ordinary_link_target(selected.readlink())
                instruction_check_input_anchor(target)
                if not target.is_absolute():
                    target = selected.parent / target
                pending = [*target.parts[1:], *pending]
                current = Path(target.anchor)
                if os.name == "nt":
                    current = instruction_external_input_prefix(current)
                identity = (str(current), tuple(pending))
                if identity in seen:
                    raise InstructionContractValidationError(
                        "Input ancestor aliases contain a cycle."
                    )
                seen.add(identity)
                continue
        except OSError as error:
            raise InstructionContractValidationError(
                f"Cannot inspect input ancestor: {os_error_diagnostic(error)}."
            ) from error
        if not stat.S_ISDIR(status.st_mode):
            raise InstructionContractValidationError(
                "A validator input ancestor is not a directory."
            )
        current = instruction_external_input_prefix(selected) if os.name == "nt" else selected


def instruction_normalized_suffix_path(repo_root: Path, suffix: str) -> str:
    """Normalize each suffix component lexically without traversing above its prior path."""
    current = repo_root
    for part in Path(suffix).parts:
        selected = Path(os.path.abspath(current / part))
        try:
            selected.relative_to(current)
            selected.relative_to(repo_root)
        except ValueError as error:
            raise InstructionContractValidationError(
                "A validator input path escapes the repository root. "
                "Choose an input path inside the repository root."
            ) from error
        current = selected
    return current.relative_to(repo_root).as_posix()


def instruction_input_lookup_path(repo_root: Path, path: str) -> str:
    """Return a normalized lookup key while preserving the checked no-follow boundary."""
    return instruction_normalized_suffix_path(
        repo_root, instruction_input_raw_suffix(repo_root, path)
    )


def instruction_file_spellings(repo_root: Path, paths: Iterable[str]) -> dict[str, set[str]]:
    """Return spelling witnesses without exposing raw Git command diagnostics."""
    try:
        return _instruction_file_spellings(repo_root, paths)
    except GitInventoryCommandError as error:
        reason = "emitted unexpected diagnostics" if error.unexpected_stderr else "failed"
        raise InstructionContractValidationError(
            f"Git index spelling lookup {reason} (exit code {error.exit_code}). "
            "Check repository ownership, access permissions, and Git configuration, then retry."
        ) from error


def _instruction_file_spellings(repo_root: Path, paths: Iterable[str]) -> dict[str, set[str]]:
    """Return observed spelling witnesses from this root's index and directory entries.

    The supplemental index stream keeps its two smallest distinct spellings per
    key. Together with the bounded literal query, these preserve mismatch tests
    and the first sorted mismatch for each expected spelling, not enumeration
    of every indexed alias.
    """
    repo_root = repo_root.resolve()
    relative_paths = [instruction_input_lookup_path(repo_root, path) for path in paths]
    found: dict[str, set[str]] = {path: set() for path in relative_paths if path != "."}
    if not found:
        return {}
    prefix = own_worktree_git_prefix(repo_root)
    if prefix is not None:
        pathspecs = [f":(icase,literal){path}" for path in found]
        index = run_bounded_git(
            repo_root, [*prefix, "ls-files", "-z", "--cached", "--", *pathspecs]
        )
        indexed_paths: dict[str, set[str]] = {}
        requested_keys = {instruction_spelling_key(path) for path in found}

        def add_index_spellings(output: bytes) -> None:
            records = output.split(b"\0")
            if records[-1] or any(not record for record in records[:-1]):
                raise InstructionContractValidationError(
                    "Git index spelling lookup returned malformed output."
                )
            for record in records[:-1]:
                match = decode_git_output(record, "index spelling lookup")
                key = instruction_spelling_key(match)
                if key in requested_keys:
                    indexed_paths.setdefault(key, set()).add(match)

        add_index_spellings(index)
        # Git's literal icase query can omit Unicode-equivalent index-only
        # names, including non-ASCII names that fold to an ASCII request.
        # NFD and default casefold never delete code points. A longer raw
        # record therefore cannot match any requested normalized key.
        maximum_characters = max(map(len, requested_keys))
        # Git names may contain opaque bytes. Preserve them without confusing
        # them with a real replacement character or rejecting unrelated names.
        decoder = codecs.getincrementaldecoder("utf-8")(errors="surrogateescape")
        record_parts: list[str] = []
        record_characters = 0
        supplemental: dict[str, set[str]] = {}

        def consume_index_spellings(chunk: bytes, *, final: bool = False) -> None:
            nonlocal record_characters
            decoded = decoder.decode(chunk, final=final)
            fragments = decoded.split("\0")
            for offset, fragment in enumerate(fragments):
                if record_characters <= maximum_characters:
                    record_characters = min(
                        maximum_characters + 1, record_characters + len(fragment)
                    )
                    if record_characters <= maximum_characters and fragment:
                        record_parts.append(fragment)
                    elif record_characters > maximum_characters:
                        record_parts.clear()
                if offset == len(fragments) - 1:
                    continue
                if record_characters == 0:
                    raise InstructionContractValidationError(
                        "Git index spelling lookup returned malformed output."
                    )
                if record_characters <= maximum_characters:
                    match = "".join(record_parts)
                    key = instruction_spelling_key(match)
                    if key in requested_keys:
                        witnesses = supplemental.setdefault(key, set())
                        witnesses.add(match)
                        if len(witnesses) > 2:
                            witnesses.remove(max(witnesses))
                record_parts.clear()
                record_characters = 0

        run_bounded_git(
            repo_root,
            [*prefix, "ls-files", "-z", "--cached", "--"],
            receive_stdout=consume_index_spellings,
        )
        consume_index_spellings(b"", final=True)
        if record_characters:
            raise InstructionContractValidationError(
                "Git index spelling lookup returned malformed output."
            )
        for key, witnesses in supplemental.items():
            indexed_paths.setdefault(key, set()).update(witnesses)
        for path, spellings in found.items():
            spellings.update(indexed_paths.get(instruction_spelling_key(path), ()))
    for path, spellings in found.items():
        if not spellings - {path}:
            spellings.update(directory_input_spellings(repo_root, path))
    return found


def refuse_misspelled_inputs(
    repo_root: Path, paths: Iterable[str], *, input_labels: Iterable[str] | None = None
) -> None:
    """Raise a contract-domain error before a misspelled fixed input can be used."""
    repo_root = repo_root.resolve()
    requested_paths = list(paths)
    labels: list[str | None]
    if input_labels is None:
        labels = [None] * len(requested_paths)
    else:
        labels = list(input_labels)
        if len(labels) != len(requested_paths) or any(
            not isinstance(label, str)
            or len(label) > 64
            or re.fullmatch(r"instruction profile|--[a-z][a-z-]*", label) is None
            for label in labels
        ):
            raise InstructionContractValidationError("Invalid validator input labels.")
    expected_paths: list[str] = []
    for path, label in zip(requested_paths, labels, strict=True):
        try:
            expected_paths.append(instruction_input_raw_suffix(repo_root, path))
        except InstructionContractValidationError as error:
            if label is None:
                raise
            raise InstructionContractValidationError(f"Invalid {label} input: {error}") from error
    found = instruction_file_spellings(repo_root, expected_paths)
    for expected in expected_paths:
        lookup = instruction_normalized_suffix_path(repo_root, expected)
        if lookup == ".":
            continue
        for observed in sorted(found[lookup] - {expected}):
            remedy = (
                "Correct the input option or declaration to use the observed spelling. "
                "The host normalizes the requested spelling."
                if lookup != expected
                or instruction_spelling_key(observed) != instruction_spelling_key(expected)
                else "Do not overwrite an existing entry. For an indexed path, restore its indexed "
                "spelling on disk if needed and that destination is unused, then use git mv through "
                "an unused temporary path. For an untracked path, use a filesystem rename through "
                "an unused temporary path. Rename to the expected spelling only when that "
                "destination is unused. If a distinct entry already has the expected spelling, "
                "preserve it and move conflicting entries to distinct unused final names."
            )
            raise InstructionContractValidationError(
                f"Incorrect spelling for {expected!r}: found {observed!r}. {remedy}"
            )


def index_policy_lines(lines: list[str]) -> PolicyLineIndex:
    """Index exact line occurrences and inclusive next-heading offsets once."""
    positions: dict[str, list[int]] = {}
    next_headings = [len(lines)] * (len(lines) + 1)
    for offset in range(len(lines) - 1, -1, -1):
        line = lines[offset]
        positions.setdefault(line, []).append(offset)
        next_headings[offset] = offset if is_policy_heading(line) else next_headings[offset + 1]
    for offsets in positions.values():
        offsets.reverse()
    return PolicyLineIndex(positions, next_headings)


def section_body(
    lines: list[str], heading: str, index: PolicyLineIndex | None = None
) -> list[str] | None:
    """Return one unique heading's direct body, ending at the next ATX heading."""
    if index is None:
        index = index_policy_lines(lines)
    matches = index.positions.get(heading, [])
    if len(matches) != 1:
        return None
    start = matches[0] + 1
    return lines[start : index.next_headings[start]]


def policy_inventory_digest(expected: object, observed: object) -> str:
    """Bind a waiver to both the expected contract and its observed deviation."""
    return hashlib.sha256(
        json.dumps([expected, observed], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def section_boundary_failure(
    lines: list[str], section: RequiredSection, index: PolicyLineIndex | None = None
) -> str | None:
    """Reject unknown section boundaries without claiming ownership beyond the declared end.

    Non-null successors must be unique. The mismatch identity includes all live
    content up to the declared successor (or EOF), so waiving one added heading
    cannot silently authorize changed content below that heading.
    """
    if index is None:
        index = index_policy_lines(lines)
    starts = index.positions.get(section.heading, [])
    start = starts[0] + 1 if len(starts) == 1 else 0
    successors = (
        index.positions.get(section.next_heading, []) if section.next_heading is not None else []
    )
    next_offset = index.next_headings[start]
    actual_next = lines[next_offset] if next_offset < len(lines) else None
    unique_successor = len(starts) == 1 and (
        section.next_heading is None or (len(successors) == 1 and successors[0] >= start)
    )
    if actual_next != section.next_heading or not unique_successor:
        end = successors[0] if len(successors) == 1 and successors[0] >= start else len(lines)
        observed = [normalize_policy_paragraph(line) for line in lines[start:end] if line]
        identity = policy_inventory_digest(
            section.next_heading, [actual_next, len(successors), observed]
        )
        return f"section:{section.heading}:boundary:{identity}"
    return None


def policy_table_end(lines: list[str], start: int) -> int:
    """Return the end of a contiguous run of leading-pipe rows."""
    index = start
    while index < len(lines) and lines[index].startswith("|"):
        index += 1
    return index


def parse_policy_table(rows: list[str]) -> RequiredTable:
    """Decode one strict table, independently of its surrounding policy blocks."""
    cells: list[tuple[str, ...]] = []
    for row in rows:
        if not row.endswith("|") or "\\|" in row:
            raise InstructionContractValidationError("Malformed policy table row.")
        row_cells = tuple(cell.strip(" \t") for cell in row[1:-1].split("|"))
        if any(POLICY_CELL_PATTERN.fullmatch(cell) is None for cell in row_cells):
            raise InstructionContractValidationError("Noncanonical observed policy cell.")
        cells.append(row_cells)
    if (
        len(cells) < 3
        or len(cells[0]) < 2
        or any(len(row) != len(cells[0]) for row in cells)
        or any(not re.fullmatch(r":?-{3,}:?", cell) for cell in cells[1])
        or any(not cell for row in (cells[0], *cells[2:]) for cell in row)
        or len({row[0] for row in cells[2:]}) != len(cells[2:])
    ):
        raise InstructionContractValidationError("Malformed or duplicate policy table.")
    return RequiredTable(cells[0], tuple(cells[2:]))


def is_policy_table_boundary(line: str) -> bool:
    """Identify the operative rows that end a strict policy table."""
    return not line or is_policy_heading(line)


def policy_evidence_lines(
    body: list[str], required_tables: Collection[RequiredTable]
) -> tuple[list[str], list[str] | None]:
    """Separate clause evidence and optionally retain tables for order recovery."""
    lines = body.copy()
    order_lines: list[str] | None = None
    start = 0
    while start < len(body):
        if not body[start].startswith("|"):
            start += 1
            continue
        end = policy_table_end(body, start)
        lines[start:end] = [""] * (end - start)
        if required_tables and end < len(body) and not is_policy_table_boundary(body[end]):
            try:
                table = parse_policy_table(body[start:end])
            except InstructionContractValidationError:
                # The strict inventory pass reports any legacy row error.
                table = None
            if table in required_tables:
                # Content attached to an exact required table is not a separate
                # clause. Resume ordinary diagnostics after a real separator.
                attachment_start = end
                while end < len(body) and not is_policy_table_boundary(body[end]):
                    end += 1
                if order_lines is None:
                    order_lines = body.copy()
                blanks = [""] * (end - attachment_start)
                order_lines[attachment_start:end] = blanks
                lines[attachment_start:end] = blanks
        start = end
    return lines, order_lines


def parse_policy_body(
    lines: list[str],
    *,
    blocks: list[PolicyBlock] | None = None,
    hard_breaks: list[str] | None = None,
    tables_requiring_boundary: Collection[RequiredTable] | None = None,
) -> tuple[list[str], list[RequiredTable]]:
    """Parse full paragraph/list-item clauses and strict, unescaped pipe tables.

    Inline pipes and multiline table cells are outside this policy subset.
    Malformed tables raise rather than quietly dropping decision rows. The
    source reader supplies operative rows. Required tables end at an empty
    operative row, a following heading, or the end of the section.
    """
    paragraphs: list[str] = []
    tables: list[RequiredTable] = []
    paragraph: list[str] = []

    def finish_paragraph() -> None:
        if not paragraph:
            return
        value = normalize_policy_paragraph(" ".join(paragraph))
        paragraphs.append(value)
        if blocks is not None:
            blocks.append(("paragraph", value))
        if hard_breaks is not None and any(
            line.endswith("  ")
            and not is_policy_thematic_break(line)
            and not is_policy_thematic_break(following)
            for line, following in pairwise(paragraph)
        ):
            hard_breaks.append("\n".join(paragraph))
        paragraph.clear()

    index = 0
    while index < len(lines):
        line = lines[index]
        boundary = (
            not line or is_policy_heading(line) or line.startswith("|") or starts_policy_list(line)
        )
        if boundary and paragraph:
            finish_paragraph()
        if line.startswith("|"):
            end = policy_table_end(lines, index)
            table = parse_policy_table(lines[index:end])
            if (
                end < len(lines)
                and not is_policy_table_boundary(lines[end])
                and (tables_requiring_boundary is None or table in tables_requiring_boundary)
            ):
                raise InstructionContractValidationError(
                    "A policy table must end before a blank line, a heading, or the end of the section."
                )
            index = end
            tables.append(table)
            if blocks is not None:
                blocks.append(("table", table))
            continue
        if line and not is_policy_heading(line):
            paragraph.append(line)
        index += 1
    finish_paragraph()
    return paragraphs, tables


def expected_policy_blocks(section: RequiredSection) -> list[PolicyBlock]:
    """Expand explicit or default interleaving without duplicating clause content."""
    order = section.required_block_order or (
        ("paragraph",) * len(section.required_paragraphs)
        + ("table",) * len(section.required_tables)
    )
    paragraphs = iter(normalize_policy_paragraph(value) for value in section.required_paragraphs)
    tables = iter(section.required_tables)
    return [(kind, next(paragraphs) if kind == "paragraph" else next(tables)) for kind in order]


def serialized_policy_blocks(blocks: list[PolicyBlock]) -> list[object]:
    """Keep typed source inventories serializable in content-bound waiver identities."""
    return [
        ([kind, value.headers, value.rows] if isinstance(value, RequiredTable) else [kind, value])
        for kind, value in blocks
    ]


def section_applies(section: RequiredSection, included_modules: set[str] | None) -> bool:
    """Apply all sections upstream and only retained section module sets downstream."""
    return included_modules is None or set(section.requires_modules).issubset(included_modules)


def applicable_section_boundary(
    section: RequiredSection,
    sections: dict[str, RequiredSection],
    live_lines: set[str],
    included_modules: set[str] | None,
    cache: dict[str, str | None] | None = None,
) -> RequiredSection:
    """Skip only absent, inapplicable declared successors in an acyclic catalog.

    A present optional heading remains the exact boundary, including when the
    separate protected-guide checks require an explicit stale-section waiver.
    Applicable or uncontracted successors cannot be skipped.
    """
    successor = section.next_heading
    if cache is None:
        cache = {}
    skipped: list[str] = []
    while successor in sections and successor not in live_lines:
        assert successor is not None
        if successor in cache:
            successor = cache[successor]
            break
        following = sections[successor]
        if section_applies(following, included_modules):
            break
        skipped.append(successor)
        successor = following.next_heading
    for heading in skipped:
        cache[heading] = successor
    return replace(section, next_heading=successor)


def roster_table_cells(line: str) -> tuple[str, ...]:
    """Split a source row at unescaped pipes and discard optional outer pipes."""
    source = line.strip(" \t")
    pipes = [match.start() for match in re.finditer(r"\\[\\|]|\|", source) if match[0] == "|"]
    if not pipes:
        return (source,)
    first = 0
    cells: list[str] = []
    for end in pipes:
        cells.append(source[first:end].strip(" \t"))
        first = end + 1
    cells.append(source[first:].strip(" \t"))
    if pipes[0] == 0:
        del cells[0]
    if pipes[-1] == len(source) - 1:
        cells.pop()
    return tuple(cell.replace(r"\|", "|") for cell in cells)


def roster_block_boundary(line: str) -> bool:
    """Detect operative block starts that end a table row run."""
    return (
        not line
        or line.startswith(">")
        or is_policy_heading(line)
        or starts_policy_list(line)
        or is_policy_thematic_break(line)
    )


ROSTER_TABLE_ALIGNMENT_CELL = re.compile(r":?-+:?")


def validate_roster_tables(
    lines: list[str], columns: tuple[str, ...], table_spans: list[range]
) -> None:
    """Validate live row shape without pinning local prose, labels, or row order."""
    required = set(columns)
    ids: set[str] = set()
    row = 0
    while row < len(lines):
        start = row
        header = lines[row]
        if roster_block_boundary(header):
            row += 1
            continue
        header_cells = roster_table_cells(header)
        looks_like_header = header.lstrip(" \t").startswith("|") or (
            len(header_cells) > 1 and not required.isdisjoint(header_cells)
        )
        if row + 1 == len(lines) or roster_block_boundary(lines[row + 1]):
            if looks_like_header:
                raise InstructionContractValidationError("Roster table has no separator.")
            row += 1
            continue

        separator = lines[row + 1]
        separator_cells = roster_table_cells(separator)
        alignment = tuple(
            ROSTER_TABLE_ALIGNMENT_CELL.fullmatch(cell) is not None for cell in separator_cells
        )
        looks_like_table = looks_like_header or (
            ("|" in header or "|" in separator or ":" in separator) and any(alignment)
        )
        if not looks_like_table:
            row += 1
            continue
        if not separator_cells or not all(alignment) or len(header_cells) != len(separator_cells):
            raise InstructionContractValidationError("Malformed roster table separator.")
        if any(header_cells.count(column) != 1 for column in columns):
            raise InstructionContractValidationError("Missing or duplicate required roster header.")

        required_indices = [offset for offset, name in enumerate(header_cells) if name in required]
        id_index = header_cells.index("ID") if "ID" in required else None
        row += 2
        first_data_row = row
        while row < len(lines) and not roster_block_boundary(lines[row]):
            cells = roster_table_cells(lines[row])
            if len(cells) != len(header_cells):
                raise InstructionContractValidationError("Ragged roster table row.")
            if any(not cells[offset].strip() for offset in required_indices):
                raise InstructionContractValidationError("Empty required roster cell.")
            if id_index is not None:
                identifier = cells[id_index].strip()
                if identifier in ids:
                    raise InstructionContractValidationError("Duplicate stakeholder ID.")
                ids.add(identifier)
            row += 1
        if row == first_data_row:
            raise InstructionContractValidationError("Roster table has no data rows.")
        table_spans.append(range(start, row))
    if not table_spans:
        raise InstructionContractValidationError("Roster section has no live tables.")


def roster_section_failures(
    lines: list[str],
    section: RequiredSection,
    index: PolicyLineIndex,
    table_spans: list[range],
) -> list[str]:
    """Check a table-shape section and collect verified spans relative to its body."""
    prefix = f"section:{section.heading}"
    starts = index.positions.get(section.heading, [])
    if len(starts) != 1:
        return [prefix]
    start = starts[0] + 1
    level = len(section.heading.split(maxsplit=1)[0])
    end = len(lines)
    in_table = False
    for position in range(start, len(lines)):
        line = lines[position]
        heading = re.match(r"^ {0,3}(#{1,6})(?:[ \t]|$)", line)
        if heading and len(heading[1]) <= level:
            end = position
            break
        if (
            not in_table
            and position > start
            and re.fullmatch(r" {0,3}(?:=+|-+)[ \t]*", line)
            and not roster_block_boundary(lines[position - 1])
            and (line.lstrip(" ").startswith("=") or level >= 2)
        ):
            end = position - 1
            break
        if roster_block_boundary(line):
            in_table = False
        elif not in_table and position + 1 < len(lines):
            # A table's rows cannot be promoted to Setext headings.
            header = roster_table_cells(line)
            separator_line = lines[position + 1]
            separator = roster_table_cells(separator_line)
            in_table = (
                len(header) == len(separator)
                and (len(header) > 1 or "|" in separator_line or ":" in separator_line)
                and all(ROSTER_TABLE_ALIGNMENT_CELL.fullmatch(cell) for cell in separator)
            )

    next_heading = lines[end] if end < len(lines) else None
    expected = section.next_heading
    failures: list[str] = []
    successors = index.positions.get(expected, []) if expected is not None else []
    unique = expected is None or len(successors) == 1
    if next_heading != expected or not unique:
        declared_end = (
            successors[0] if len(successors) == 1 and successors[0] >= end else len(lines)
        )
        identity = policy_inventory_digest(
            expected, [next_heading, unique, lines[start:declared_end]]
        )
        failures.append(f"{prefix}:boundary:{identity}")

    body = lines[start:end]
    try:
        validate_roster_tables(body, section.required_table_columns, table_spans)
    except InstructionContractValidationError as error:
        identity = policy_inventory_digest(section.required_table_columns, [str(error), body])
        failures.append(f"{prefix}:table-columns:{identity}")
    return failures


def section_failures(
    text: str,
    sections: tuple[RequiredSection, ...],
    included_modules: set[str] | None = None,
    *,
    required_text: str | None = None,
    original_row_offset: int = 0,
) -> list[str]:
    """Return stable, individually waivable failures for scoped policy contracts."""
    if required_text is not None and not sections:
        return []
    failures: list[str] = []
    if required_text is None:
        lines = operative_markdown_lines(text)
        ambiguous_html = [line for line in lines if line.startswith(POLICY_HTML_AMBIGUITY_PREFIX)]
    else:
        original_rows = read_policy_source(text)
        # Required eligibility uses the authoring boundary. Original grammar
        # diagnostics still use the unprojected source and its existing reader.
        github_rows = iter_policy_source(text.removeprefix("\ufeff"), authoring_metadata=True)
        original_section_rows: dict[int, PolicySourceRow] = {}
        github_ambiguities: set[tuple[int, str]] = set()
        for row in github_rows:
            if not row.value:
                continue
            line = row.line_number - original_row_offset
            if row.mark == "ambiguous_html":
                github_ambiguities.add((line, row.value))
            else:
                original_section_rows[line] = row
        original_ambiguities = [
            (row.line_number - original_row_offset, row.value)
            for row in original_rows
            if row.mark == "ambiguous_html" and row.value
        ]
        ambiguous_html = [value for _, value in original_ambiguities]
        remaining_original_ambiguities = Counter(original_ambiguities)
        lines = []
        for row in iter_policy_source(required_text, authoring_metadata=True):
            if row.mark == "ambiguous_html" and row.value:
                ambiguity_key = row.line_number, row.value
                if remaining_original_ambiguities[ambiguity_key]:
                    remaining_original_ambiguities[ambiguity_key] -= 1
                else:
                    ambiguous_html.append(row.value)
                if ambiguity_key in github_ambiguities:
                    # Preserve section-local evidence for an aligned mark,
                    # alongside the independently waivable grammar finding.
                    lines.append(row.value)
                    continue
            original_row = original_section_rows.get(row.line_number)
            if original_row is None or not row.value:
                lines.append("")
            elif row.mark is None and (
                original_row.mark == "unsupported"
                or (is_policy_heading(row.value) and original_row.value != row.value)
            ):
                # Keep body evidence without establishing a boundary absent from
                # the aligned original row.
                lines.append("[unsupported original policy] " + row.value)
            else:
                lines.append(row.value)
    document_identity = hashlib.sha256(text.encode("utf-8")).hexdigest() if ambiguous_html else ""
    sections_by_heading = {section.heading: section for section in sections}
    live_lines = set(lines)
    line_index = index_policy_lines(lines)
    successor_cache: dict[str, str | None] = {}
    for section in sections:
        if not section_applies(section, included_modules):
            continue
        prefix = f"section:{section.heading}"
        expected_blocks = expected_policy_blocks(section)
        if ambiguous_html:
            expected_section: tuple[object, ...] = (
                section.heading,
                section.next_heading,
                section.required_paragraphs,
                [(table.headers, table.rows) for table in section.required_tables],
                section.required_block_order,
            )
            if section.required_table_columns:
                expected_section = (*expected_section, section.required_table_columns)
            identity = policy_inventory_digest(
                expected_section, [ambiguous_html, document_identity]
            )
            failures.append(f"{prefix}:html-grammar:{identity}")
        boundary = applicable_section_boundary(
            section, sections_by_heading, live_lines, included_modules, successor_cache
        )
        roster_tables: list[range] = []
        if section.required_table_columns:
            failures.extend(roster_section_failures(lines, boundary, line_index, roster_tables))
            if not section.required_paragraphs and not section.required_tables:
                continue
        else:
            boundary_failure = section_boundary_failure(lines, boundary, line_index)
            if boundary_failure is not None:
                failures.append(boundary_failure)
        body = section_body(lines, section.heading, line_index)
        if body is None:
            failures.append(prefix)
            body = []
        if not section.required_tables:
            # Shape-only tables can separate direct paragraphs without becoming
            # an unexpected exact table. Child tables stay outside this body.
            for table in roster_tables:
                if table.start >= len(body):
                    break
                end = min(table.stop, len(body))
                body[table.start : end] = [""] * (end - table.start)
        paragraph_lines, order_lines = policy_evidence_lines(body, section.required_tables)
        hard_breaks: list[str] = []
        paragraphs, _ = parse_policy_body(paragraph_lines, hard_breaks=hard_breaks)
        if hard_breaks:
            identity = policy_inventory_digest(
                serialized_policy_blocks(expected_blocks), hard_breaks
            )
            failures.append(f"{prefix}:hard-break:{identity}")
        malformed = False
        observed_blocks: list[PolicyBlock] = []
        observed_tables: object
        try:
            _, tables = parse_policy_body(
                body, blocks=observed_blocks, tables_requiring_boundary=section.required_tables
            )
        except InstructionContractValidationError:
            malformed = True
            tables = []
            observed_tables = {
                "malformed": [line for line in body if line.startswith("|")],
                "body": body,
            }
            observed_blocks.clear()
            if order_lines is not None and section.required_paragraphs:
                try:
                    # Validate the original pipe rows without crediting attached text.
                    parse_policy_body(body, tables_requiring_boundary=())
                    parse_policy_body(
                        order_lines,
                        blocks=observed_blocks,
                        tables_requiring_boundary=section.required_tables,
                    )
                except InstructionContractValidationError:
                    observed_blocks.clear()
        else:
            observed_tables = {
                "parsed": [(table.headers, table.rows) for table in tables],
                "blocks": serialized_policy_blocks(observed_blocks),
            }
        table_identity = policy_inventory_digest(
            serialized_policy_blocks(expected_blocks), observed_tables
        )
        table_anchor = f"{prefix}:tables:{table_identity}"
        # Ordered, complete paragraphs prevent scattered keywords or reordered
        # decision steps from substituting for the operative contract.
        cursor = 0
        paragraph_offsets: dict[str, list[int]] = {}
        for offset, paragraph in enumerate(paragraphs):
            paragraph_offsets.setdefault(paragraph, []).append(offset)
        for paragraph in section.required_paragraphs:
            expected = normalize_policy_paragraph(paragraph)
            offsets = paragraph_offsets.get(expected, [])
            offset_index = bisect_left(offsets, cursor)
            if offset_index < len(offsets):
                cursor = offsets[offset_index] + 1
            else:
                identity = hashlib.sha256(expected.encode("utf-8")).hexdigest()
                failures.append(f"{prefix}:paragraph:{identity}")
        expected_paragraphs = [
            normalize_policy_paragraph(value) for value in section.required_paragraphs
        ]
        expected_positions: dict[str, int] = {}
        for offset, value in enumerate(expected_paragraphs):
            expected_positions.setdefault(value, offset)
        positions = [
            expected_positions[value] for value in paragraphs if value in expected_positions
        ]
        if any(value not in expected_positions for value in paragraphs) or positions != sorted(
            set(positions)
        ):
            identity = policy_inventory_digest(
                serialized_policy_blocks(expected_blocks), observed_tables
            )
            failures.append(f"{prefix}:paragraphs:{identity}")
        if malformed or tables != list(section.required_tables):
            failures.append(table_anchor)
        if section.required_paragraphs and section.required_tables and observed_blocks:
            expected_ranks = {block: offset for offset, block in enumerate(expected_blocks)}
            observed_ranks = [
                expected_ranks[block] for block in observed_blocks if block in expected_ranks
            ]
            if observed_ranks != sorted(observed_ranks):
                identity = policy_inventory_digest(
                    serialized_policy_blocks(expected_blocks),
                    serialized_policy_blocks(observed_blocks),
                )
                failures.append(f"{prefix}:blocks:{identity}")
    return list(dict.fromkeys(failures))


MARKDOWN_LINK_LIST_MARKER = re.compile(r"(?:[-+*]|[0-9]{1,9}[.)])(?= |$)")


def markdown_html_token_ends(
    text: str, *, loader_inline: bool = False, pinned_authoring: bool = False
) -> dict[int, int]:
    """Index raw HTML tokens without reparsing shared malformed tag suffixes.

    This lexical index does not remove source. The inline scanner consults it
    only outside accepted Markdown components and matched code spans.
    """
    positions = {
        token: [match.start() for match in re.finditer(re.escape(token), text)]
        for token in ('"', "'", ">", "-->", "?>", "]]>")
    }
    adjacent_comment_close = re.compile(r"-{2,}+>")
    if pinned_authoring:
        # The pinned inline lexer consumes groups of three hyphens before
        # reserving two for its closer. Index each whole run only once.
        positions["-->"] = [
            run.end() - 3
            for run in re.finditer(r"(?<!-)-{2,}+>", text)
            if (run.end() - run.start()) % 3 == 0
        ]
    tails: dict[int, int] = {}
    value_spaces = CLAUDE_ECMASCRIPT_SPACE if loader_inline else r" \t\n\f\r"
    spaces = value_spaces + r"\v" if pinned_authoring else value_spaces
    space = re.compile(rf"[{spaces}]+")
    attribute = re.compile(r"[A-Za-z_:][A-Za-z0-9_.:-]*")
    unquoted = re.compile(rf"[^{value_spaces}\"'=<>`]+")

    def following(token: str, start: int) -> int:
        """Find a terminator using its once-built ordered index."""
        offsets = positions[token]
        index = bisect_left(offsets, start)
        return offsets[index] + len(token) if index < len(offsets) else -1

    def tag_tail(start: int) -> int:
        """Memoize deterministic attribute transitions, including invalid tails."""
        trail: list[int] = []
        index = start
        end = -1
        while index not in tails:
            trail.append(index)
            if text.startswith(">", index) or text.startswith("/>", index):
                end = index + (1 if text[index] == ">" else 2)
                break
            spacing = space.match(text, index)
            if spacing is None:
                break
            index = spacing.end()
            if text.startswith(">", index) or text.startswith("/>", index):
                end = index + (1 if text[index] == ">" else 2)
                break
            name = attribute.match(text, index)
            if name is None:
                break
            index = name.end()
            spacing = space.match(text, index)
            equals = spacing.end() if spacing is not None else index
            if text[equals : equals + 1] != "=":
                continue
            index = equals + 1
            spacing = space.match(text, index)
            if spacing is not None:
                index = spacing.end()
            if index < len(text) and text[index] in "\"'":
                index = following(text[index], index + 1)
                if index < 0:
                    break
            else:
                value = unquoted.match(text, index)
                if value is None:
                    break
                index = value.end()
        else:
            end = tails[index]
        for offset in trail:
            tails[offset] = end
        return end

    ends: dict[int, int] = {}
    tag = re.compile(r"</?[A-Za-z][A-Za-z0-9-]*")
    loader_opening = re.compile(r"<[A-Za-z][\w-]*", re.ASCII)
    loader_closing = re.compile(r"</[A-Za-z][\w:-]*", re.ASCII)
    if loader_inline:
        declaration = re.compile(rf"<![A-Za-z]+[{spaces}]")
    elif pinned_authoring:
        declaration = re.compile(rf"<![A-Z]+[{spaces}]+")
    else:
        declaration = re.compile(r"<![A-Za-z]")
    for opening in re.finditer("<", text):
        start = opening.start()
        end = -1
        if text.startswith("<!--", start):
            if text.startswith("<!-->", start):
                end = start + 5
            elif text.startswith("<!--->", start):
                end = start + 6
            else:
                body_start = start + 4
                adjacent = (
                    adjacent_comment_close.match(text, body_start) if pinned_authoring else None
                )
                if adjacent is None:
                    end = following("-->", body_start)
                elif (adjacent.end() - body_start) % 3 == 0:
                    # An adjacent run includes the opener's hyphens in the
                    # full-text index, so measure it from the body instead.
                    end = adjacent.end()
                else:
                    end = following("-->", adjacent.end())
        elif text.startswith("<?", start):
            end = following("?>", start + 2)
        elif text.startswith("<![CDATA[", start):
            end = following("]]>", start + 9)
        elif (declaration_start := declaration.match(text, start)) is not None:
            end = following(">", declaration_start.end())
        else:
            is_closing = text.startswith("</", start)
            tag_pattern = (
                (loader_closing if is_closing else loader_opening) if loader_inline else tag
            )
            name = tag_pattern.match(text, start)
            if name is not None:
                if is_closing:
                    spacing = space.match(text, name.end())
                    index = spacing.end() if spacing is not None else name.end()
                    end = index + 1 if text[index : index + 1] == ">" else -1
                else:
                    end = tag_tail(name.end())
        if end >= 0:
            ends[start] = end
    return ends


def markdown_link_html_block_end(content: str, *, paragraph_active: bool) -> re.Pattern[str] | None:
    """Recognize the seven raw block families without changing policy grammar."""
    if not content.lstrip(" ").startswith("<"):
        return None
    if re.match(r"^ {0,3}<!--", content):
        return re.compile(r"-->")
    if POLICY_HTML_LITERAL_START.match(content):
        return POLICY_HTML_LITERAL_END
    for opening, closing in (
        (r"<\?", r"\?>"),
        (r"<![A-Za-z]", ">"),
        (r"<!\[CDATA\[", r"\]\]>"),
    ):
        if re.match(r"^ {0,3}" + opening, content):
            return re.compile(closing)
    if POLICY_HTML_BLOCK_START.match(content):
        return POLICY_HTML_BLANK_END
    start = markdown_prefix_end(content, 0)
    if paragraph_active or start > 3 or content[start : start + 1] != "<":
        return None
    name = re.match(r"</?([A-Za-z][A-Za-z0-9-]*)", content[start:])
    if name is None or (
        not content.startswith("</", start)
        and name.group(1).lower() in {"pre", "script", "style", "textarea"}
    ):
        return None
    end = markdown_html_token_ends(content).get(start)
    if end is not None and not content[end:].strip(" \t"):
        return POLICY_HTML_BLANK_END
    return None


# The pinned renderer recognizes source as a block tag. The link inspector's
# grammar retains a different tag inventory for existing callers.
_AUTHORING_BLOCK_START = re.compile(
    _HTML_BLOCK_START_PREFIX + "source" + _HTML_BLOCK_START_SUFFIX,
    re.IGNORECASE | re.ASCII,
)
_AUTHORING_DELIMITED_BLOCKS = (
    (re.compile(r"^ {0,3}<!--"), re.compile(r"-->")),
    (re.compile(r"^ {0,3}<\?"), re.compile(r"\?>")),
    (re.compile(r"^ {0,3}<![A-Z]"), re.compile(r">")),
    (re.compile(r"^ {0,3}<!\[CDATA\["), re.compile(r"\]\]>")),
)
_AUTHORING_FOOTNOTE_START = re.compile(r" {0,3}\[\^[^\] \t]+\]:[ ]*")


def authoring_html_block_end(content: str, *, paragraph_active: bool) -> re.Pattern[str] | None:
    """Classify HTML block starts with the pinned cmark-gfm block rules."""
    if POLICY_HTML_LITERAL_START.match(content):
        return POLICY_HTML_LITERAL_END
    for opening, closing in _AUTHORING_DELIMITED_BLOCKS:
        if opening.match(content):
            return closing
    if _AUTHORING_BLOCK_START.match(content):
        return POLICY_HTML_BLANK_END
    start = markdown_prefix_end(content, 0)
    if not paragraph_active and start <= 3 and re.match(r"</?[A-Za-z]", content[start : start + 3]):
        end = markdown_html_token_ends(content, pinned_authoring=True).get(start)
        if end is not None and not content[end:].strip(" \t\f"):
            return POLICY_HTML_BLANK_END
    return None


def markdown_prefix_end(line: str, offset: int) -> int:
    """Count structural spaces without slicing or rescanning the remaining line."""
    while offset < len(line) and line[offset] == " ":
        offset += 1
    return offset


def markdown_link_container(
    line: str, offset: int, *, paragraph_active: bool = False
) -> tuple[str, int] | None:
    """Recognize one quote or list prefix in a column-expanded structural view."""
    start = markdown_prefix_end(line, offset)
    if start - offset > 3 or start >= len(line):
        return None
    if line[start] == ">":
        end = start + 1
        return "quote", end + (end < len(line) and line[end] == " ")
    marker = MARKDOWN_LINK_LIST_MARKER.match(line, start)
    if marker is None:
        return None
    end = marker.end()
    content = markdown_prefix_end(line, end)
    if paragraph_active and (
        content == len(line) or (marker.group()[0].isdigit() and int(marker.group()[:-1]) != 1)
    ):
        return None
    padding = content - end
    return "list", end + (padding if content < len(line) and 1 <= padding <= 4 else 1)


AuthoringInlineBoundary = Literal[
    "container", "heading", "setext", "thematic", "table-header", "table-delimiter", "table-row"
]


def markdown_indented_code_lines(
    text: str,
    definition_ends: dict[int, int] | None = None,
    *,
    include_indented: bool = True,
    indented_lines: set[int] | None = None,
    active_definitions: set[int] | None = None,
    content_columns: dict[int, int] | None = None,
    footnote_block_rows: dict[int, bool] | None = None,
    allow_ordered: Callable[[int], bool] | None = None,
    authoring_blocks: list[list[tuple[int, int]]] | None = None,
    authoring_boundaries: dict[int, AuthoringInlineBoundary] | None = None,
    authoring_table_paragraphs: list[range] | None = None,
    lazy_lines: set[int] | None = None,
) -> set[int]:
    """Locate literal blocks using container margins and paragraph context.

    A structural view expands tabs to four-column stops; callers still scan the
    original lines, so destinations and their exception identities are untouched.
    Container steps consume prefixes monotonically. Literal fenced content never
    creates containers, but its opening line can establish a containing list.
    """
    code_lines: set[int] = set()
    containers: list[tuple[str, int]] = []
    quote_positions: list[int] = []
    empty_list: int | None = None
    paragraph_active = False
    definition_end = 0
    footnote_definition_end = 0
    active_fence: MarkdownFence | None = None
    active_html_end: re.Pattern[str] | None = None
    classify_html = (
        markdown_link_html_block_end if authoring_blocks is None else authoring_html_block_end
    )
    authoring_steps = 0
    authoring_paragraph_start = 0
    authoring_paragraph_tail = (0, "")
    authoring_table = False
    table_header_tested = False
    physical = markdown_lines(text)
    if allow_ordered is None:
        allow_ordered = markdown_ordered_fence_guard(physical, markdown_document=True)
    outside_openers: dict[int, tuple[support.FenceContainer, ...]] = {}
    footnote_prose: dict[int, support.FootnoteProse] = {}
    footnotes = (
        footnote_fence_rows(
            physical,
            markdown_document=True,
            outer_opening_containers=outside_openers,
            post_fence_prose=footnote_prose,
        )
        if authoring_blocks is None
        else {}
    )
    for line_number, raw_line in enumerate(physical, 1):
        if line_number <= definition_end:
            continue
        row = line_number - 1
        if row in footnotes:
            if (outside := outside_openers.get(row)) is not None:
                containers[:] = outside
                quote_positions[:] = [
                    index for index, (kind, _) in enumerate(outside) if kind == "quote"
                ]
                empty_list = None
                active_html_end = None
            code_lines.add(line_number)
            active_fence = None
            paragraph_active = False
            continue
        if (prose := footnote_prose.get(row)) is not None:
            if content_columns is not None:
                content_columns[line_number] = prose.column
            if prose.starts_block and footnote_block_rows is not None:
                footnote_block_rows[line_number] = prose.heading
            if (
                definition_ends is not None
                and line_number in definition_ends
                and (prose.starts_block or line_number == footnote_definition_end + 1)
            ):
                definition_end = footnote_definition_end = definition_ends[line_number]
                if active_definitions is not None:
                    active_definitions.add(line_number)
            continue
        line = expand_markdown_tabs(raw_line)
        if active_fence is not None and authoring_blocks is None:
            fence_content = active_fence_content(line, active_fence)
            if fence_content is not None:
                code_lines.add(line_number)
                if parse_fence_close_from_content(
                    fence_content,
                    fence_character=active_fence.character,
                    minimum_length=active_fence.length,
                    allow_arbitrary_indent=active_fence.allow_arbitrary_indent,
                    source_line=raw_line,
                ):
                    active_fence = None
                paragraph_active = False
                continue
            active_fence = None
        opened_fence = (
            parse_markdown_fence_open(
                line, MARKDOWN_FENCE_CONTEXT, row=row, allow_ordered=allow_ordered
            )
            if authoring_blocks is None
            else None
        )
        offset = 0
        matched = 0
        space_end = 0
        for kind, margin in containers:
            if authoring_blocks is not None:
                authoring_steps += 1
                if authoring_steps > 8 * MAXIMUM_INPUT_BYTES:
                    raise RawHtmlInspectionError(
                        "Markdown container inspection exceeds its work limit"
                    )
            if offset >= space_end:
                space_end = markdown_prefix_end(line, offset)
            start = space_end
            if kind == "quote":
                if start - offset > 3 or start == len(line) or line[start] != ">":
                    break
                offset = start + 1
                offset += offset < len(line) and line[offset] == " "
            elif start == len(line):
                # Blank lines may retain a list without its indentation.
                offset = start
                quote_index = bisect_left(quote_positions, matched)
                matched = (
                    quote_positions[quote_index]
                    if quote_index < len(quote_positions)
                    else len(containers)
                )
                break
            elif start - offset >= margin:
                offset += margin
            else:
                break
            matched += 1
        if content_columns is not None:
            content_columns[line_number] = offset
        content = line[offset:]
        blank = not content.strip(" ")
        if blank and empty_list is not None:
            # An item starting empty cannot consume another initial blank line.
            matched = min(matched, empty_list)
        empty_list = None
        if active_fence is not None and authoring_blocks is not None:
            if matched == len(containers):
                code_lines.add(line_number)
                if parse_fence_close_from_content(
                    content,
                    fence_character=active_fence.character,
                    minimum_length=active_fence.length,
                    allow_arbitrary_indent=False,
                ):
                    active_fence = None
                paragraph_active = False
                continue
            active_fence = None
        if active_html_end is not None:
            if matched == len(containers):
                code_lines.add(line_number)
                ends_here = active_html_end.search(content) is not None
                if authoring_blocks is not None and not (
                    active_html_end is POLICY_HTML_BLANK_END and ends_here
                ):
                    authoring_blocks[-1].append((line_number, offset))
                if ends_here:
                    active_html_end = None
                paragraph_active = False
                continue
            active_html_end = None
        html_end = classify_html(content, paragraph_active=paragraph_active)
        if authoring_blocks is not None:
            opened_fence = parse_markdown_fence_open(content, MARKDOWN_FENCE_CONTEXT)
        starts_footnote = (
            authoring_blocks is not None and _AUTHORING_FOOTNOTE_START.match(content) is not None
        )
        heading = is_policy_heading(content)
        underline = re.fullmatch(r" {0,3}(?:=+|-+)[ ]*", content) is not None
        setext = paragraph_active and matched == len(containers) and underline
        thematic = is_policy_thematic_break(content)
        separator = thematic or (underline if authoring_boundaries is None else setext)
        starts_container = markdown_link_container(
            line,
            offset,
            paragraph_active=paragraph_active and matched == len(containers),
        )
        if authoring_boundaries is not None:
            full = matched == len(containers)
            within_leaf = (
                full
                and not blank
                and not heading
                and not thematic
                and starts_container is None
                and opened_fence is None
                and html_end is None
                and not starts_footnote
                and not content.startswith("    ")
            )
            # An open table has already won the block choice. Setext-like
            # lines stay cells until a new block or a container change.
            if authoring_table and within_leaf:
                first_nonspace = content.lstrip(" \t")
                if not first_nonspace.startswith("|") or first_nonspace[1:].strip(" \t\v\f"):
                    authoring_boundaries[line_number] = "table-row"
                    continue
            authoring_table = False
            if within_leaf and paragraph_active and not table_header_tested and not setext:
                delimiter_columns = authoring_table_delimiter_columns(content)
                if delimiter_columns:
                    table_header_tested = True
                    header_row, header = authoring_paragraph_tail
                    if delimiter_columns == len(authoring_table_cells(header)):
                        if authoring_table_paragraphs is not None:
                            authoring_table_paragraphs.append(
                                range(authoring_paragraph_start, header_row)
                            )
                        authoring_boundaries[header_row] = "table-header"
                        authoring_boundaries[line_number] = "table-delimiter"
                        paragraph_active = False
                        authoring_table = True
                        continue
        if (
            paragraph_active
            and not blank
            and not heading
            and not separator
            and starts_container is None
            and opened_fence is None
            and html_end is None
            and not starts_footnote
        ):
            # Indentation alone cannot interrupt an open paragraph, including
            # lazy continuations that omit a quote or list prefix.
            if authoring_boundaries is not None:
                authoring_paragraph_tail = line_number, content
            if lazy_lines is not None and matched < len(containers):
                lazy_lines.add(line_number)
            continue
        del containers[matched:]
        while quote_positions and quote_positions[-1] >= matched:
            quote_positions.pop()
        paragraph_active = False
        if authoring_boundaries is not None:
            table_header_tested = False
        if blank or setext:
            if setext and authoring_boundaries is not None:
                authoring_boundaries[line_number] = "setext"
            continue
        opens_container = False
        thematic_start, thematic_end = markdown_thematic_suffix(line)
        while not (
            thematic_start <= offset <= thematic_end
            and markdown_prefix_end(line, offset) - offset <= 3
        ):
            if authoring_blocks is not None:
                footnote = _AUTHORING_FOOTNOTE_START.match(line, offset)
                if footnote is not None:
                    containers.append(("footnote", 4))
                    opens_container = True
                    offset = footnote.end()
                    continue
            container = markdown_link_container(line, offset)
            if container is None:
                break
            kind, end = container
            if kind == "quote":
                quote_positions.append(len(containers))
                opens_container = True
            if kind == "list":
                opens_container = True
                if markdown_prefix_end(line, end) >= len(line):
                    empty_list = len(containers)
            containers.append((kind, end - offset))
            offset = end
        if content_columns is not None:
            content_columns[line_number] = offset
        content = line[offset:]
        if markdown_prefix_end(line, offset) - offset >= 4:
            if include_indented:
                code_lines.add(line_number)
            if indented_lines is not None:
                indented_lines.add(line_number)
            continue
        if definition_ends is not None and line_number in definition_ends:
            definition_end = definition_ends[line_number]
            if active_definitions is not None:
                active_definitions.add(line_number)
            continue
        html_end = classify_html(content, paragraph_active=False)
        if html_end is not None:
            code_lines.add(line_number)
            if authoring_blocks is not None:
                authoring_blocks.append([(line_number, offset)])
            if not html_end.search(content):
                active_html_end = html_end
            continue
        active_fence = (
            opened_fence
            if authoring_blocks is None
            else parse_markdown_fence_open(content, MARKDOWN_FENCE_CONTEXT)
        )
        if active_fence is not None:
            code_lines.add(line_number)
        heading = is_policy_heading(content)
        thematic = is_policy_thematic_break(content)
        if authoring_boundaries is not None:
            if heading:
                authoring_boundaries[line_number] = "heading"
            elif thematic:
                authoring_boundaries[line_number] = "thematic"
            elif opens_container:
                authoring_boundaries[line_number] = "container"
        paragraph_active = bool(content.strip(" ")) and not (
            active_fence is not None
            or heading
            or thematic
            or (
                authoring_boundaries is None
                and re.fullmatch(r" {0,3}(?:=+|-+)[ ]*", content) is not None
            )
        )
        if paragraph_active and authoring_boundaries is not None:
            authoring_paragraph_start = line_number
            authoring_paragraph_tail = line_number, content
    return code_lines


def markdown_reference_definition_ends(
    spans: list[list[tuple[int, str]]],
    *,
    verify_labels: bool = False,
    github: bool = False,
    work: MarkdownComponentWork | None = None,
) -> dict[int, int]:
    """Index complete definition boundaries in the chosen reading."""
    active_work = work if work is not None else MarkdownComponentWork()
    ends: dict[int, int] = {}
    for span in spans:
        text = "\n".join(line for _, line in span)
        if "]:" not in text:
            continue
        starts: list[int] = []
        offset = 0
        for _, line in span:
            starts.append(offset)
            offset += len(line) + 1
        labels, closes = markdown_delimiter_pairs(text)
        definitions = {
            opening: closing
            for opening, closing in labels
            if text[closing + 1 : closing + 2] == ":"
            and (
                not verify_labels
                or (
                    markdown_reference_label(text, opening, closing) is not None
                    and bool(text[opening + 1 : closing].strip(" \t\r\n\v\f"))
                )
            )
        }
        if not definitions:
            continue
        span_work = active_work.for_span(text, span[0][0])
        if work is not None and not github:
            # Check source starts independently of either reading's earlier consumption.
            for opening, closing in definitions.items():
                line_index = bisect_right(starts, opening) - 1
                line_start = starts[line_index]
                common = markdown_link_component(
                    text, opening, closing, closes, None, line_start, work=span_work
                )
                alternate = markdown_link_component(
                    text, opening, closing, closes, None, line_start, github=True, work=span_work
                )
                if common != alternate:
                    active_work.definition_differences.add(span[line_index][0])
        for opening, end, _target_start, _target_end in markdown_link_candidates(
            text,
            starts,
            None,
            github=github,
            span_work=span_work,
            delimiters=(labels, closes),
            verified_definition_openings=set(definitions) if verify_labels else None,
        ):
            if opening in definitions:
                first = bisect_right(starts, opening) - 1
                last = bisect_right(starts, end - 1) - 1
                ends[span[first][0]] = span[last][0]
    return ends


@dataclass(frozen=True)
class MarkdownLinkLayout:
    """Hold the alternate span and reference inputs prepared for one document."""

    source: str
    fence_context: str
    spans: list[list[tuple[int, str]]]
    reference_labels: set[str]
    definition_lines: set[int]


def markdown_link_spans(
    text: str,
    fence_context: str,
    reference_labels: set[str] | None = None,
    definition_lines: set[int] | None = None,
    *,
    github: bool = False,
    work: MarkdownComponentWork | None = None,
    compare_link_layout: bool = False,
) -> list[list[tuple[int, str]]]:
    """Locate contextual definitions while removing literal blocks from link spans."""
    if (
        github
        and work is not None
        and (prepared := work.alternate_layout) is not None
        and prepared.source == text
        and prepared.fence_context == fence_context
    ):
        if reference_labels is not None:
            reference_labels.update(prepared.reference_labels)
        if definition_lines is not None:
            definition_lines.update(prepared.definition_lines)
        return prepared.spans

    plain_markdown = fence_context == MARKDOWN_FENCE_CONTEXT
    compare_link_layout = compare_link_layout and not github and ("](" in text or "]:" in text)
    content_columns: dict[int, int] = {}
    footnote_blocks: dict[int, bool] = {}
    allow_ordered = (
        markdown_ordered_fence_guard(markdown_lines(text), markdown_document=True)
        if plain_markdown
        else None
    )
    lazy_lines: set[int] = set()
    comparison_spans = None
    initial_columns: dict[int, int] | None = None
    literal_lines: set[int] = set()

    def live_spans_for(
        masked_rows: set[int], columns: dict[int, int], *, github_layout: bool
    ) -> list[list[tuple[int, str]]]:
        return markdown_live_link_spans(
            text,
            fence_context,
            masked_rows,
            content_columns=columns,
            footnote_block_rows=footnote_blocks,
            lazy_lines=lazy_lines if github_layout else None,
        )

    if plain_markdown:
        indented_lines: set[int] = set()
        literal_lines = markdown_indented_code_lines(
            text,
            indented_lines=None if github else indented_lines,
            content_columns=content_columns,
            lazy_lines=lazy_lines if github or work is not None else None,
            footnote_block_rows=footnote_blocks,
            allow_ordered=allow_ordered,
        )
        spans = live_spans_for(
            literal_lines if github else literal_lines - indented_lines,
            content_columns,
            github_layout=github,
        )
        # Keep the CommonMark inventory and compare definitions without letting
        # earlier literal text consume a GitHub-only definition.
        if not github and work is not None and indented_lines and "]:" in text:
            comparison_spans = live_spans_for(literal_lines, content_columns, github_layout=True)
        if compare_link_layout:
            # The CommonMark masking pass updates its columns. GitHub uses
            # the original paragraph-prefix view for both span passes.
            initial_columns = content_columns.copy()
    else:
        spans = markdown_live_link_spans(text, fence_context, set())
    definition_ends = markdown_reference_definition_ends(spans, github=github, work=work)
    comparison_ends = definition_ends
    if comparison_spans is not None:
        comparison_ends = markdown_reference_definition_ends(comparison_spans, work=work)
    active_definitions: set[int] = set()
    if plain_markdown:
        # GitHub classifies paragraph prefixes before extracting definitions.
        # The masking pass must preserve that source view for inline scanning.
        code_lines = markdown_indented_code_lines(
            text,
            definition_ends,
            active_definitions=active_definitions,
            content_columns=None if github else content_columns,
            allow_ordered=allow_ordered,
        )
    else:
        code_lines = set()
        active_definitions.update(definition_ends)
    alternate_ends: dict[int, int] | None = None
    alternate_definitions: set[int] = set()
    alternate_code_lines: set[int] | None = None
    if work is not None and not github:
        differing_starts = work.definition_differences
        if differing_starts & active_definitions:
            work.definition_differs = True
        elif differing_starts or comparison_ends != definition_ends:
            # Compare the definitions that survive the alternate reading's block context.
            alternate_ends = markdown_reference_definition_ends(
                comparison_spans if comparison_spans is not None else spans,
                github=True,
                work=work,
            )
            if plain_markdown:
                alternate_code_lines = markdown_indented_code_lines(
                    text,
                    alternate_ends,
                    active_definitions=alternate_definitions,
                    allow_ordered=allow_ordered,
                )
            else:
                alternate_definitions = set(alternate_ends)
            work.definition_differs = (
                bool(differing_starts & alternate_definitions)
                or alternate_definitions != active_definitions
                or any(
                    definition_ends[start] != alternate_ends[start] for start in active_definitions
                )
            )
    labels = (
        markdown_definition_labels(spans, active_definitions)
        if active_definitions and (reference_labels is not None or initial_columns is not None)
        else set()
    )
    if reference_labels is not None:
        reference_labels.update(labels)
    if definition_lines is not None:
        definition_lines.update(active_definitions)
    if not plain_markdown:
        # Embedded markup shares physical spans, but the definition index can
        # still recognize different rows in the two readings.
        if (
            compare_link_layout
            and work is not None
            and not work.needs_alternate_reading
            and "]:" in text
        ):
            if alternate_ends is None:
                alternate_ends = markdown_reference_definition_ends(spans, github=True, work=work)
            work.definition_differs = alternate_ends != definition_ends
        return spans
    live_spans = live_spans_for(code_lines, content_columns, github_layout=github)
    if initial_columns is None or work is None or work.definition_differs:
        return live_spans

    # Comparing two tails in the same CommonMark span cannot detect a
    # component that belongs to a different GitHub span.
    alternate_source = comparison_spans
    if alternate_source is None and "]:" in text:
        alternate_source = live_spans_for(literal_lines, initial_columns, github_layout=True)
    if alternate_source is None:
        alternate_source = spans
    if alternate_ends is None or comparison_spans is None:
        alternate_ends = (
            markdown_reference_definition_ends(alternate_source, github=True, work=work)
            if "]:" in text
            else {}
        )
        alternate_code_lines = None
    if alternate_ends == definition_ends:
        alternate_code_lines = code_lines
        alternate_definitions = active_definitions
    elif alternate_code_lines is None:
        alternate_definitions = set()
        alternate_code_lines = markdown_indented_code_lines(
            text,
            alternate_ends,
            active_definitions=alternate_definitions,
            allow_ordered=allow_ordered,
        )

    alternate_spans = live_spans_for(alternate_code_lines, initial_columns, github_layout=True)
    alternate_labels = (
        markdown_definition_labels(alternate_source, alternate_definitions)
        if alternate_definitions
        else set()
    )
    if (
        alternate_definitions != active_definitions
        or alternate_labels != labels
        or [span for span in alternate_spans if any("[" in row for _, row in span)]
        != [span for span in live_spans if any("[" in row for _, row in span)]
    ):
        work.alternate_layout = MarkdownLinkLayout(
            text, fence_context, alternate_spans, alternate_labels, alternate_definitions
        )
    return live_spans


def markdown_live_link_spans(
    text: str,
    fence_context: str,
    code_lines: set[int],
    *,
    content_columns: dict[int, int] | None = None,
    footnote_block_rows: dict[int, bool] | None = None,
    authoring_boundaries: dict[int, AuthoringInlineBoundary] | None = None,
    lazy_lines: set[int] | None = None,
) -> list[list[tuple[int, str]]]:
    """Partition live inline text without bridging fences, blank lines or blocks."""
    spans: list[list[tuple[int, str]]] = []
    current: list[tuple[int, str]] = []
    previous_line = 0
    quote_depth = 0
    lines = (
        tuple(enumerate(markdown_lines(text), 1))
        if fence_context == MARKDOWN_FENCE_CONTEXT
        else lines_outside_markdown_fences(
            text, fence_context=fence_context, markdown_document=False
        )
    )
    for line_number, line in lines:
        if line_number in code_lines:
            continue
        depth, offset = consume_blockquote_prefix(
            line, allow_arbitrary_indent=fence_context != MARKDOWN_FENCE_CONTEXT
        )
        content = line[offset:]
        list_match = LIST_MARKER_RE.match(content) if authoring_boundaries is None else None
        boundary = (
            authoring_boundaries.get(line_number) if authoring_boundaries is not None else None
        )
        starts_container = list_match is not None or boundary == "container"
        footnote_block = footnote_block_rows is not None and line_number in footnote_block_rows
        heading = (
            is_policy_heading(content) if authoring_boundaries is None else boundary == "heading"
        )
        if footnote_block_rows is not None and footnote_block_rows.get(line_number, False):
            heading = True
        separator = (
            re.fullmatch(r" {0,3}(?:[-*_][ \t]*){3,}| {0,3}=+[ \t]*", content) is not None
            if authoring_boundaries is None
            else boundary in {"setext", "thematic"}
        )
        # A plain unprefixed line can lazily continue a quote/list paragraph.
        new_container = authoring_boundaries is None and depth != quote_depth and depth != 0
        if current and (
            line_number != previous_line + 1
            or new_container
            or starts_container
            or footnote_block
            or heading
            or separator
        ):
            spans.append(current)
            current = []
        blank = not content.strip(" \t")
        if not blank and content_columns is not None:
            content = markdown_source_content(
                line,
                content_columns.get(line_number, 0),
                expand_remaining_indent=lazy_lines is None,
            )
            if lazy_lines is not None and line_number not in lazy_lines:
                content = content.lstrip(" \t")
            # A container-only row must not join adjacent link components.
            if authoring_boundaries is None:
                blank = not content.strip(" \t")
        if blank:
            if current:
                spans.append(current)
                current = []
            quote_depth = 0
        else:
            if content_columns is None and list_match:
                content = list_match.group("rest")
            current.append((line_number, content))
            if heading or separator:
                spans.append(current)
                current = []
            quote_depth = depth or quote_depth
        previous_line = line_number
    if current:
        spans.append(current)
    return spans


MAX_RENDERED_DESTINATION_DEPTH = 32


def markdown_delimiter_pairs(
    text: str, *, overdeep_parentheses: set[int] | None = None
) -> tuple[list[tuple[int, int]], dict[int, int]]:
    """Index bracket candidates and balanced parentheses in one bounded pass."""
    brackets: list[int] = []
    parentheses: list[int] = []
    depths: list[int] = []
    labels: list[tuple[int, int]] = []
    closes: dict[int, int] = {}
    index = 0
    while index < len(text):
        character = text[index]
        if character == "\\" and index + 1 < len(text) and text[index + 1] in ASCII_PUNCTUATION:
            index += 2
            continue
        if character == "[":
            brackets.append(index)
        elif character == "]" and brackets:
            labels.append((brackets.pop(), index))
        elif character == "(":
            parentheses.append(index)
            if overdeep_parentheses is not None:
                depths.append(1)
        elif character == ")" and parentheses:
            opening = parentheses.pop()
            closes[opening] = index
            if overdeep_parentheses is not None:
                depth = depths.pop()
                if depth > MAX_RENDERED_DESTINATION_DEPTH:
                    overdeep_parentheses.add(opening)
                if depths:
                    depths[-1] = max(depths[-1], depth + 1)
        index += 1
    return labels, closes


ASCII_PUNCTUATION = r"!\"#$%&'()*+,-./:;<=>?@[\]^_`{|}~"


def markdown_link_space(text: str, index: int) -> int:
    """Skip component whitespace, returning -1 if it includes multiple newlines."""
    endings = 0
    while index < len(text) and text[index] in " \t\n":
        endings += text[index] == "\n"
        if endings > 1:
            return -1
        index += 1
    return index


def markdown_link_destination(
    text: str,
    index: int,
    closes: dict[int, int],
    whitespace: list[int],
    *,
    overdeep_parentheses: set[int] | None = None,
) -> tuple[int, int, int] | None:
    """Read a destination without rescanning nested or unmatched parentheses."""
    if index >= len(text):
        return None
    start = index
    if text[index] == "<":
        index += 1
        while index < len(text):
            character = text[index]
            if character == "\\" and index + 1 < len(text) and text[index + 1] in ASCII_PUNCTUATION:
                index += 2
                continue
            if character == ">":
                return index + 1, start + 1, index
            if character in "<\n":
                return None
            index += 1
        return None
    next_space = whitespace[bisect_left(whitespace, start)]
    while index < next_space:
        character = text[index]
        if character == "\\" and index + 1 < next_space and text[index + 1] in ASCII_PUNCTUATION:
            index += 2
            continue
        if character == ")":
            break
        if character == "(":
            closing = closes.get(index)
            if (
                closing is None
                or closing >= next_space
                or (overdeep_parentheses is not None and index in overdeep_parentheses)
            ):
                return None
            index = closing + 1
        else:
            index += 1
    return (index, start, index) if index > start else None


def markdown_link_title_end(text: str, index: int) -> int:
    """Read one nonblank multiline quoted title, returning -1 when incomplete."""
    if index >= len(text) or text[index] not in "\"'(":
        return -1
    opening = text[index]
    closing = ")" if opening == "(" else opening
    index += 1
    while index < len(text):
        character = text[index]
        if character == "\\" and index + 1 < len(text) and text[index + 1] in ASCII_PUNCTUATION:
            index += 2
            continue
        if character == closing:
            return index + 1
        if opening == "(" and character == "(":
            return -1
        index += 1
    return -1


def rendered_inline_destination_end(text: str, start: int) -> int:
    """Find the consumed end of an angle or bare destination in a native link."""
    if start == len(text):
        return -1
    index = start
    if text[index] == "<":
        index += 1
        while index < len(text):
            character = text[index]
            if character == ">":
                return index + 1
            if character in "<\n":
                break
            # The pinned angle scanner skips the byte after a backslash,
            # including LF. Its delimiters are all single-byte ASCII.
            index += 2 if character == "\\" else 1
        return -1

    depth = 0
    while index < len(text):
        character = text[index]
        if character == "\\" and index + 1 < len(text) and text[index + 1] in ASCII_PUNCTUATION:
            index += 2
            continue
        if character == "(":
            depth += 1
            if depth > MAX_RENDERED_DESTINATION_DEPTH:
                return -1
        elif character == ")":
            if depth == 0:
                return index
            depth -= 1
        elif character in " \t\r\n":
            return index if index != start else -1
        index += 1
    return -1


def rendered_inline_link_tail_is_complete(tail: str) -> bool:
    """Require the destination and optional title to consume the entire tail."""
    space = " \t\v\f\r\n"
    start = len(tail) - len(tail[1:].lstrip(space))
    destination_end = rendered_inline_destination_end(tail, start)
    if destination_end < 0:
        return False
    rest = tail[destination_end:].lstrip(space)
    if rest == ")":
        return True
    if len(rest) == len(tail) - destination_end:
        return False
    if not rest.endswith(")"):
        return False
    title = rest[:-1].rstrip(space)
    if len(title) < 2 or title[0] not in "\"'(":
        return False
    opening = title[0]
    closing = ")" if opening == "(" else opening
    if opening == "(" and title[-2] == "\\":
        # The longer native title takes the final link parenthesis as its own
        # delimiter, leaving no parenthesis to close the link.
        return False
    # The native scanner can consume a backslash by itself or with the
    # punctuation that follows it. The final delimiter can therefore close
    # the title even after a backslash. Earlier delimiters need a backslash.
    return title[-1] == closing and all(
        title[index] not in (opening, closing) or title[index - 1] == "\\"
        for index in range(1, len(title) - 1)
    )


def verify_rendered_link_label(
    source: bytes, label_end: int, *, image: bool = False
) -> tuple[int, int] | None:
    """Project the exact native bracket-link interval onto its literal source label.

    The caller supplies the uniquely reconciled opening, closing bracket and
    consumed tail from the native inline trace. Offsets are UTF-8 byte offsets
    into that LF-normalized interval. The full image has no DOM text projection.
    """
    opening = b"![" if image else b"["
    label_start = len(opening)
    if (
        not source.startswith(opening)
        or not label_start <= label_end < len(source)
        or source[label_end] != ord("]")
        or b"\0" in source
        or b"\r" in source
    ):
        raise InstructionContractValidationError(
            "Rendered link source has inconsistent bracket evidence."
        )
    label = source[label_start:label_end]
    if (len(label) - len(label.rstrip(b"\\"))) % 2:
        raise InstructionContractValidationError(
            "Rendered link source has an escaped closing bracket."
        )
    try:
        tail = source[label_end + 1 :].decode("utf-8")
        label_text = label.decode("utf-8")
    except UnicodeDecodeError as error:
        raise InstructionContractValidationError(
            "Rendered link source has invalid UTF-8 evidence."
        ) from error
    if tail.startswith("("):
        complete = rendered_inline_link_tail_is_complete(tail)
    elif not tail or (
        tail.startswith("[")
        and tail.endswith("]")
        and len(source) - label_end - 3 <= 999
        and not tail[1:-1].strip(" \t\n")
    ):
        complete = (
            len(label) <= 999
            and markdown_reference_label(f"[{label_text}]", 0, len(label_text) + 1) is not None
        )
    else:
        complete = (
            tail.startswith("[")
            and tail.endswith("]")
            and len(source) - label_end - 3 <= 999
            and markdown_reference_label(tail, 0, len(tail) - 1) is not None
        )
    if not complete:
        raise InstructionContractValidationError(
            "Rendered link source has an inconsistent consumed tail."
        )
    return None if image else (label_start, label_end)


def rendered_inline_source_mask(
    spans: Sequence[RenderedPolicySourceSpan], start: int, end: int
) -> tuple[int, int]:
    """Translate verified retained syntax endpoints back to original byte offsets."""

    def original(offset: int) -> int:
        index = bisect_right(spans, offset, key=lambda span: span.retained_end)
        if index < len(spans):
            span = spans[index]
            if (
                span.retained_start <= offset < span.retained_end
                and span.retained_end - span.retained_start == span.source_end - span.source_start
            ):
                return span.source_start + offset - span.retained_start
        raise InstructionContractValidationError("Rendered inline endpoint has no original byte.")

    if not 0 <= start < end:
        raise InstructionContractValidationError("Invalid rendered inline exclusion.")
    original_start, original_end = original(start), original(end - 1) + 1
    if original_end <= original_start:
        raise InstructionContractValidationError("Rendered inline exclusion has reversed source.")
    return original_start, original_end


def rendered_bracket_inline_masks(
    source: bytes, start: int, closer: int, end: int, *, image: bool = False
) -> tuple[tuple[int, int], ...]:
    """Check the consumed tail after a replayed native bracket closer."""
    label_start = start + (2 if image else 1)
    if not 0 <= start < label_start <= closer < end <= len(source) or (
        end < len(source) and source[end] & 0xC0 == 0x80
    ):
        raise InstructionContractValidationError("Invalid rendered bracket range.")
    tail = source[closer + 1 : end]
    if tail.startswith(b"("):
        # The replay has proved the label. Only the disjoint consumed tail
        # needs a second inspection, even for deeply nested image labels.
        if not rendered_inline_link_tail_is_complete(tail.decode("utf-8")):
            raise InstructionContractValidationError("Rendered inline link tail disagrees.")
    elif tail.startswith(b"[") and tail.endswith(b"]") and tail[1:-1].strip(b" \t\n"):
        if len(tail) > 1001:
            raise InstructionContractValidationError(
                "Rendered reference link label exceeds its limit."
            )
        label_tail = tail.decode("utf-8")
        if markdown_reference_label(label_tail, 0, len(label_tail) - 1) is None:
            raise InstructionContractValidationError("Rendered reference link tail disagrees.")
    else:
        if closer - label_start > 999 or len(tail) > 1001:
            raise InstructionContractValidationError(
                "Rendered reference link label exceeds its limit."
            )
        verify_rendered_link_label(source[start:end], closer - start, image=image)
    if image:
        return ((start, end),)
    return ((start, label_start), (closer, end))


def rendered_inline_block_base(
    raw: bytes,
    origins: Sequence[PolicySourceOrigin],
    node: support.RenderedNativeNode,
    spans: Sequence[RenderedPolicySourceSpan],
) -> int:
    """Recover the native inline block offset from its verified opening."""
    if node.kind == "heading" and node.start_line == node.end_line:
        return spans[0].source_start - origins[node.start_line - 1].line_start
    if node.kind == "table_cell":
        start = spans[0].source_start
        first_text = next(
            (span.source_start for span in spans if span.retained_start < span.retained_end),
            None,
        )
        if first_text is None:
            raise InstructionContractValidationError("Rendered inline cell has no original text.")
        prefix = raw[start:first_text]
        return node.start_column - 1 + len(prefix) - len(prefix.lstrip(b" \t\v\f"))
    # Synthetic paragraphs have the original parser's zero start column.
    return node.start_column - 1


def rendered_inline_events(
    nodes: Sequence[support.RenderedNativeNode], unit: int
) -> Iterator[tuple[int, str, support.RenderedNativeNode, support.RenderedNativeNode | None, bool]]:
    """Visit significant native tokens in the order their parsing completes."""
    pending = [
        (index, False, False) for index in reversed(tuple(rendered_native_children(nodes, unit)))
    ]
    while pending:
        index, closing, image = pending.pop()
        node = nodes[index]
        children = tuple(rendered_native_children(nodes, index))
        if closing:
            child = nodes[children[0]] if len(children) == 1 else None
            kind = node.kind
            if kind == "link" and child is not None and child.kind == "text" and not node.title:
                coordinates = (node.start_line, node.start_column, node.end_line, node.end_column)
                child_coordinates = (
                    child.start_line,
                    child.start_column,
                    child.end_line,
                    child.end_column,
                )
                literal = child.literal
                if (
                    coordinates == child_coordinates
                    and literal
                    and node.url in {literal, b"http://" + literal, b"mailto:" + literal}
                ):
                    if coordinates == (0, 0, 0, 0) and b"@" in literal:
                        # Email is inserted during text postprocessing.
                        continue
                    kind = "bare_link"
            yield index, kind, node, child, image
            continue
        if node.kind in {"html_inline", "code", "footnote_reference", "softbreak", "linebreak"}:
            yield index, node.kind, node, None, image
        elif node.kind in {"link", "image"}:
            pending.append((index, True, image))
        pending.extend(
            (child, False, image or node.kind == "image") for child in reversed(children)
        )


def rendered_inline_code_runs(source: bytes) -> dict[int, list[int]]:
    """Index physical closing runs under the pinned native backtick limit."""
    runs: dict[int, list[int]] = {}
    for match in re.finditer(rb"\x60+", source):
        width = match.end() - match.start()
        if width <= 80:
            runs.setdefault(width, []).append(match.start())
    return runs


def rendered_opaque_inline_position(
    source: bytes, start: int, end: int, adjustment: int
) -> tuple[int, int | None, int]:
    """Return new logical rows, newest physical line start and native end column."""
    last_newline = source.rfind(b"\n", start, end)
    if last_newline < 0:
        return 0, None, end + adjustment
    return source.count(b"\n", start, end), last_newline + 1, end - last_newline - 1


_RENDERED_ANGLE_URI = re.compile(rb"[A-Za-z][A-Za-z0-9.+-]{1,31}:[^\x00-\x20<>]*")
_RENDERED_ANGLE_DOMAIN = rb"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_RENDERED_ANGLE_EMAIL = re.compile(
    rb"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@"
    + _RENDERED_ANGLE_DOMAIN
    + rb"(?:\."
    + _RENDERED_ANGLE_DOMAIN
    + rb")*"
)
_RENDERED_ANGLE_ENTITY = re.compile(
    rb"&(?:#([0-9]{1,8}|[xX][0-9a-fA-F]{1,8})|([A-Za-z][A-Za-z0-9]{1,31}));"
)


def rendered_angle_inline_body_agrees(body: bytes, label: bytes | None, url: bytes | None) -> bool:
    """Agree with the pinned lexical and entity rules for a core autolink."""
    email = _RENDERED_ANGLE_URI.fullmatch(body) is None
    if email and _RENDERED_ANGLE_EMAIL.fullmatch(body) is None:
        return False

    def render_entity(match: re.Match[bytes]) -> bytes:
        digits, name = match.group(1, 2)
        if digits is None:
            value = html5.get(name.decode("ascii") + ";")
            return value.encode("utf-8") if value is not None else match[0]
        codepoint = int(digits[1:], 16) if digits[:1] in {b"x", b"X"} else int(digits)
        if codepoint == 0 or codepoint > 0x10FFFF or 0xD800 <= codepoint <= 0xDFFF:
            codepoint = 0xFFFD
        return chr(codepoint).encode("utf-8")

    text = _RENDERED_ANGLE_ENTITY.sub(render_entity, body)
    return label == text and url == (b"mailto:" + text if email else text)


def replay_rendered_inline_masks(
    source: bytes,
    nodes: Sequence[support.RenderedNativeNode],
    unit: int,
    base: int,
    *,
    footnote_ranges: dict[int, tuple[int, int]] | None = None,
    html_ranges: dict[int, tuple[int, int]] | None = None,
) -> list[tuple[int, int]]:
    """Reconcile typed native inline events against the retained byte cursor."""
    events = rendered_inline_events(nodes, unit)
    event = next(events, None)
    if event is None:
        return []
    closing_ticks = rendered_inline_code_runs(source) if b"\x60" in source else {}
    punctuation = ASCII_PUNCTUATION.encode("ascii")
    # Offsets follow parser-consumed line breaks, which can differ from the
    # retained LF rows when a link tail or an escape consumes a newline.
    position = line_start = 0
    line = nodes[unit].start_line
    brackets: list[tuple[int, int, bool, bool]] = []
    footnote_openers = 0
    no_link_openers = True
    tail_work = 0
    masks: list[tuple[int, int]] = []
    while position < len(source) and event is not None:
        index, kind, node, child, inside_image = event
        adjustment = base - line_start
        column = position + adjustment + 1
        byte = source[position]
        if kind == "bare_link" and child is not None and child.literal:
            literal = child.literal
            start = node.start_column
            if literal.startswith(b"www.") and node.url != literal:
                start -= adjustment
            if position == start:
                end = position + len(literal)
                if (
                    not source.startswith(literal, position)
                    or node.start_line != line
                    or node.end_line != line
                    or node.end_column != end + adjustment
                ):
                    raise InstructionContractValidationError("Rendered bare link disagrees.")
                event = next(events, None)
                position = end
                continue

        if byte == ord("<"):
            if (
                kind == "html_inline"
                and node.literal
                and node.start_line == line
                and node.start_column == column
                and source.startswith(node.literal, position)
            ):
                end = position + len(node.literal)
                rows, latest, end_column = rendered_opaque_inline_position(
                    source, position, end - 1, adjustment + 1
                )
                if node.end_line != line + rows or node.end_column != end_column:
                    raise InstructionContractValidationError("Rendered inline HTML end disagrees.")
                masks.append((position, end))
                if html_ranges is not None and not inside_image:
                    html_ranges[index] = (position, end)
                line += rows
                if latest is not None:
                    line_start = latest
                event = next(events, None)
                position = end
                continue
            if (
                kind == "link"
                and child is not None
                and child.kind == "text"
                and not node.title
                and node.start_line == line == node.end_line
                and child.start_line == line == child.end_line
                and node.start_column == position + 1
                and child.start_column == node.start_column + adjustment + 1
                and child.end_column == node.end_column + adjustment - 1
                and position + 1 < node.end_column <= len(source)
                and source[node.end_column - 1] == ord(">")
                and source.find(b"\n", position, node.end_column) == -1
            ):
                end = node.end_column
                if not rendered_angle_inline_body_agrees(
                    source[position + 1 : end - 1], child.literal, node.url
                ):
                    raise InstructionContractValidationError("Rendered angle link disagrees.")
                masks.extend(((position, position + 1), (end - 1, end)))
                event = next(events, None)
                position = end
                continue
            if footnote_openers and re.match(
                rb"</?[A-Za-z]|<[?!]", source[position : position + 3]
            ):
                # Footnote rewriting can remove source HTML tokens from the
                # snapshot. Do not guess their extent or cursor transition.
                raise InstructionContractValidationError(
                    "Rendered inline HTML inside a footnote lacks native evidence."
                )

        if byte == ord("\x60"):
            opening_end = position + 1
            while opening_end < len(source) and source[opening_end] == ord("\x60"):
                opening_end += 1
            width = opening_end - position
            closers = closing_ticks.get(width, ())
            candidate = bisect_left(closers, opening_end)
            if candidate < len(closers):
                close = closers[candidate]
                rows, latest, end_column = rendered_opaque_inline_position(
                    source, opening_end, close, adjustment
                )
                if (
                    kind == "code"
                    and node.start_line == line
                    and node.start_column == column + width
                ):
                    text = source[opening_end:close].replace(b"\n", b" ")
                    if text.startswith(b" ") and text.endswith(b" ") and text.strip(b" "):
                        text = text[1:-1]
                    if (
                        node.literal != text
                        or node.end_line != line + rows
                        or node.end_column != end_column
                    ):
                        raise InstructionContractValidationError("Rendered inline code disagrees.")
                    event = next(events, None)
                elif not footnote_openers:
                    raise InstructionContractValidationError(
                        "Rendered inline code has no native event."
                    )
                line += rows
                if latest is not None:
                    line_start = latest
                position = close + width
                continue
            position = opening_end
            continue

        following = source[position + 1 : position + 2]
        escaped_break = byte == ord("\\") and following == b"\n"
        if byte == ord("\n") or escaped_break:
            trailing_spaces = position >= 2 and source[position - 2 : position] == b"  "
            expected = "linebreak" if escaped_break or trailing_spaces else "softbreak"
            if footnote_openers and kind == expected:
                raise InstructionContractValidationError(
                    "Rendered inline break inside a footnote has ambiguous ownership."
                )
            if kind == expected:
                event = next(events, None)
            elif not footnote_openers:
                raise InstructionContractValidationError("Rendered inline line break disagrees.")
            position += 2 if escaped_break else 1
            if not escaped_break:
                line += 1
                line_start = position
            continue
        if byte == ord("\\") and following and following[0] in punctuation:
            position += 2
            continue
        image = byte == ord("!") and following == b"[" and not source.startswith(b"![^", position)
        if byte == ord("[") or image:
            footnote = not image and following == b"^"
            footnote_openers += footnote
            if not image:
                no_link_openers = False
            brackets.append((position, column, image, footnote))
            position += 2 if image else 1
            continue
        if byte == ord("]") and brackets:
            opening, opening_column, image, footnote = brackets.pop()
            footnote_openers -= footnote
            matching_owner = kind == ("image" if image else "link") or (
                footnote and kind == "footnote_reference"
            )
            if (
                matching_owner
                and (image or not no_link_openers)
                and node.start_line == line == node.end_line
                and node.start_column == opening_column
            ):
                end = node.end_column - adjustment
                matched: tuple[tuple[int, int], ...]
                if kind == "footnote_reference":
                    if node.footnote_target is None:
                        raise InstructionContractValidationError(
                            "Rendered footnote reference disagrees."
                        )
                    matched = ((opening, end),) if end == position + 1 else ()
                else:
                    tail_work += max(1, end - position)
                    if not source.startswith(b"(", position + 1):
                        tail_work += min(position - opening, 1001)
                    if tail_work > 32 * (len(source) + 1):
                        raise support.RenderedPhraseEvidenceError(
                            "inline tail proof exceeds its work limit"
                        )
                    try:
                        matched = rendered_bracket_inline_masks(
                            source, opening, position, end, image=image
                        )
                    except InstructionContractValidationError:
                        # Two openers on separate retained rows can share
                        # the saved column. A failed tail consumes neither.
                        matched = ()
                if matched:
                    masks.extend(matched)
                    if (
                        kind == "footnote_reference"
                        and footnote_ranges is not None
                        and not inside_image
                    ):
                        footnote_ranges[index] = (opening, end)
                    if kind == "link":
                        no_link_openers = True
                    event = next(events, None)
                    position = end
                    continue
        position += 1
    if event is not None:
        raise InstructionContractValidationError(
            "Rendered inline replay did not reconcile native events."
        )
    return masks


def rendered_reference_has_live_source(
    origins: Sequence[PolicySourceOrigin],
    spans: Sequence[RenderedPolicySourceSpan],
    start: int,
    end: int,
) -> bool:
    """Check every original row crossed by a verified footnote reference."""
    first = bisect_right(spans, start, key=lambda span: span.source_end)
    if first == len(spans) or not spans[first].source_start <= start < end <= spans[-1].source_end:
        raise InstructionContractValidationError("Rendered footnote reference has no source range.")
    number = spans[first].line_number
    position = start
    while position < end:
        if not 1 <= number <= len(origins):
            raise InstructionContractValidationError(
                "Rendered footnote reference has no source row."
            )
        origin = origins[number - 1]
        if not origin.body_start <= position < origin.line_end:
            raise InstructionContractValidationError(
                "Rendered footnote reference has invalid source rows."
            )
        kept = origin.kept_spans
        if kept is None:
            return False
        row_end = min(origin.body_end, end)
        if position < row_end:
            index = bisect_right(kept, (position, origin.body_end + 1)) - 1
            if index < 0 or row_end > kept[index][1]:
                return False
        position = origin.line_end
        number += 1
    return True


def merge_rendered_source_masks(
    masks: Iterable[tuple[int, int]],
) -> tuple[tuple[int, int], ...]:
    """Join intersecting original-source exclusions without bridging a gap."""
    merged: list[tuple[int, int]] = []
    for start, end in sorted(masks):
        if merged and start <= merged[-1][1]:
            previous_start, previous_end = merged[-1]
            merged[-1] = previous_start, max(previous_end, end)
        else:
            merged.append((start, end))
    return tuple(merged)


def mask_rendered_hidden_source(
    unit: RenderedPolicyUnitSource,
    boundaries: dict[int, tuple[bool, bool]],
) -> RenderedPolicyUnitSource:
    """Project proven hidden DOM gaps back to the exact original source."""
    masks = list(unit.inline_exclusions)
    hidden_start: int | None = None
    for number, (index, start, end) in enumerate(unit.authored_html_ranges):
        states = boundaries.get(index)
        if states is None:
            raise InstructionContractValidationError(
                "Rendered authored HTML has no visibility proof."
            )
        before, after = states
        if number == 0 and before:
            hidden_start = unit.spans[0].source_start
        if before != (hidden_start is not None):
            raise InstructionContractValidationError("Rendered hidden source boundaries disagree.")
        if hidden_start is not None and not after:
            if hidden_start < start:
                masks.append((hidden_start, start))
            hidden_start = None
        elif not before and after:
            hidden_start = end
    if hidden_start is not None and hidden_start < unit.spans[-1].source_end:
        masks.append((hidden_start, unit.spans[-1].source_end))
    return replace(unit, inline_exclusions=merge_rendered_source_masks(masks))


def verify_rendered_inline_exclusions(
    raw: bytes,
    origins: Sequence[PolicySourceOrigin],
    nodes: Sequence[support.RenderedNativeNode],
    unit: RenderedPolicyUnitSource,
) -> RenderedPolicyUnitSource:
    """Attach original-source masks from the live tree's retained inline input."""
    owner = nodes[unit.node_index]
    content = (owner.content or b"").rstrip(b" \t\r\n")
    if not content or not unit.spans:
        return unit
    base = rendered_inline_block_base(raw, origins, owner, unit.spans)
    footnote_ranges: dict[int, tuple[int, int]] = {}
    html_ranges: dict[int, tuple[int, int]] = {}
    masks = replay_rendered_inline_masks(
        content,
        nodes,
        unit.node_index,
        base,
        footnote_ranges=footnote_ranges,
        html_ranges=html_ranges,
    )
    live_references = []
    for reference, (start, end) in footnote_ranges.items():
        absolute_start, absolute_end = rendered_inline_source_mask(unit.spans, start, end)
        if rendered_reference_has_live_source(origins, unit.spans, absolute_start, absolute_end):
            live_references.append(reference)
    original_masks = (rendered_inline_source_mask(unit.spans, start, end) for start, end in masks)
    return replace(
        unit,
        inline_exclusions=merge_rendered_source_masks(original_masks),
        live_footnote_references=tuple(live_references),
        authored_html_ranges=tuple(
            (index, *rendered_inline_source_mask(unit.spans, start, end))
            for index, (start, end) in html_ranges.items()
        ),
    )


def verified_rendered_policy_units(
    tree: support.RenderedNativeTree,
    origins: PolicySourceOrigins,
    *,
    original_candidate_rows: frozenset[int] | None = None,
) -> tuple[RenderedPolicyUnitSource, ...]:
    """Build original-source and inline evidence for units of the live native tree."""
    if origins.has_ambiguous_html:
        raise support.RenderedPhraseEvidenceError(
            "the original source uses an ambiguous HTML block boundary"
        )
    raw = tree.source_bytes
    nodes = tree.nodes
    physical_openers: dict[int, list[support.RenderedNativeNode]] = {}
    inline_owners: list[int | None] = []
    visibility_units: set[int] = set()
    for index, node in enumerate(nodes):
        if node.kind in {"item", "tasklist", "block_quote"}:
            physical_openers.setdefault(node.start_line, []).append(node)
        if original_candidate_rows is not None:
            owner = inline_owners[node.parent] if node.parent is not None else None
            if node.kind in {"paragraph", "heading", "table_cell"}:
                owner = index
            if owner is not None and node.kind in {"html_inline", "footnote_reference"}:
                visibility_units.add(owner)
            inline_owners.append(owner)
    for row in physical_openers.values():
        row.sort(key=lambda node: node.start_column)
    owners: list[int | None] = []
    units: list[RenderedPolicyUnitSource] = []
    for index, node in enumerate(nodes):
        owner = owners[node.parent] if node.parent is not None else None
        if node.kind == "footnote_definition":
            owner = index
        owners.append(owner)
        if node.kind == "table":
            candidates = verify_rendered_native_table_units(
                raw, origins, nodes, index, physical_openers=physical_openers
            )
        elif node.kind in {"paragraph", "heading"}:
            spans = verify_rendered_native_text_source(
                raw, origins, nodes, index, physical_openers=physical_openers
            )
            candidates = (RenderedPolicyUnitSource(index, spans),)
        else:
            continue
        for unit in candidates:
            if (
                original_candidate_rows is not None
                and unit.node_index not in visibility_units
                and not any(span.line_number in original_candidate_rows for span in unit.spans)
            ):
                continue
            if any(origins[span.line_number - 1].kept_spans for span in unit.spans):
                units.append(
                    verify_rendered_inline_exclusions(
                        raw, origins, nodes, replace(unit, footnote_owner=owner)
                    )
                )
    return tuple(units)


def markdown_link_opening_is_image(text: str, opening: int) -> bool:
    """Return whether a bracket opening follows an unescaped image marker."""
    if opening == 0 or text[opening - 1] != "!":
        return False
    backslashes = 0
    index = opening - 2
    while index >= 0 and text[index] == "\\":
        backslashes += 1
        index -= 1
    # Escaped backslashes leave the following bang active; an odd run escapes it.
    return backslashes % 2 == 0


def markdown_code_span_ends(text: str) -> dict[int, int]:
    """Index equal-width backtick closers without repeated suffix searches.

    Closing runs remain eligible after a backslash inside code. Outside code,
    escaping the first tick of a longer run leaves a shorter opening run.
    """
    nearest: dict[int, int] = {}
    ends: dict[int, int] = {}
    for match in reversed(list(re.finditer(r"`+", text))):
        start, end = match.span()
        width = end - start
        if width in nearest:
            ends[start] = nearest[width]
        if width > 1 and width - 1 in nearest:
            ends[start + 1] = nearest[width - 1]
        nearest[width] = end
    return ends


GITHUB_DESTINATION_SPACES = " \t\r\n"
GITHUB_INLINE_SPACES = GITHUB_DESTINATION_SPACES + "\v\f"


def github_markdown_link_destination(
    text: str,
    index: int,
    closes: dict[int, int],
    whitespace: list[int] | None,
    *,
    reference_boundary: bool,
) -> tuple[int, int, int] | None:
    """Read GitHub destination bounds in the original input coordinates."""
    if index >= len(text):
        return None
    start = index
    if text[index] == "<":
        index += 1
        while index < len(text):
            character = text[index]
            if character == "\\":
                index += 2
                continue
            if character in "<\n":
                return None
            if character == ">":
                if index + 1 < len(text) or reference_boundary:
                    return index + 1, start + 1, index
                return None
            index += 1
        return None

    assert whitespace is not None
    next_space = whitespace[bisect_left(whitespace, start)]
    if next_space == start:
        return None
    while index < next_space:
        character = text[index]
        if character == "\\" and index + 1 < next_space and text[index + 1] in ASCII_PUNCTUATION:
            index += 2
            continue
        if character == ")":
            break
        if character == "(":
            closing = closes.get(index, next_space)
            if closing >= next_space:
                index = next_space
                break
            index = closing + 1
        else:
            index += 1
    if index == len(text) and not reference_boundary:
        return None
    return index, start, index


def github_markdown_link_title_end(text: str, index: int) -> int:
    """Find the longest title recognized by the pinned GitHub grammar."""
    if index >= len(text) or text[index] not in "\"'(":
        return -1
    opening = text[index]
    closing = ")" if opening == "(" else opening
    best_end = -1
    for position in range(index + 1, len(text)):
        character = text[position]
        if character == "\0":
            break
        # The grammar allows literal backslashes as well as escape sequences.
        # An escaped-looking closing delimiter can also be the final one.
        can_escape = text[position - 1] == "\\"
        if character == closing:
            best_end = position + 1
            if not can_escape:
                break
        elif opening == "(" and character == "(" and not can_escape:
            break
    return best_end


def github_markdown_link_space(text: str, index: int, *, reference: bool) -> int:
    """Skip inline separators or one reference-definition line ending."""
    spaces = " \t" if reference else GITHUB_INLINE_SPACES
    while index < len(text) and text[index] in spaces:
        index += 1
    if reference and index < len(text) and text[index] in "\r\n":
        index += 2 if text.startswith("\r\n", index) else 1
        while index < len(text) and text[index] in spaces:
            index += 1
    return index


def markdown_definition_ending(text: str, start: int, *, github: bool) -> bool:
    """Check the final source line after a destination or candidate title."""
    if github:
        while start < len(text) and text[start] in " \t":
            start += 1
        return start == len(text) or text[start] in "\r\n"
    end = text.find("\n", start)
    return not text[start : len(text) if end < 0 else end].strip(" \t")


def markdown_component_tail(text: str, end: int, *, reference: bool, github: bool) -> int | None:
    """Finish one known destination under its component and reading rules."""
    if github:
        after_space = github_markdown_link_space(text, end, reference=reference)
        title_end = github_markdown_link_title_end(text, after_space) if after_space > end else -1
        if reference:
            for start in (title_end, end):
                if start < 0:
                    continue
                if markdown_definition_ending(text, start, github=True):
                    return start
            return None
        final = (
            github_markdown_link_space(text, title_end, reference=False)
            if title_end >= 0
            else after_space
        )
        return final + 1 if final < len(text) and text[final] == ")" else None

    after_space = markdown_link_space(text, end)
    if after_space < 0:
        return None
    if not reference and after_space < len(text) and text[after_space] == ")":
        return after_space + 1
    title_end = markdown_link_title_end(text, after_space) if after_space > end else -1
    if reference:
        if title_end >= 0 and markdown_definition_ending(text, title_end, github=False):
            return title_end
        if markdown_definition_ending(text, end, github=False):
            return end
    elif title_end >= 0:
        final = markdown_link_space(text, title_end)
        if final >= 0 and final < len(text) and text[final] == ")":
            return final + 1
    return None


@dataclass
class MarkdownSpanWork:
    """Cache coordinate lookups in one physical text span."""

    text: str
    first_line: int = 0
    whitespace: dict[bool, list[int]] = dataclass_field(default_factory=dict)
    tails: dict[tuple[bool, bool, int], int | None] = dataclass_field(default_factory=dict)

    @cached_property
    def github_tail_text(self) -> str:
        """Model cmark's source NUL replacement without shifting character offsets."""
        return self.text.replace("\0", "\ufffd")

    def destination_spaces(self, *, github: bool) -> list[int]:
        """Index bare destination boundaries only once they are needed."""
        if github not in self.whitespace:
            if github:
                positions = [
                    i for i, char in enumerate(self.text) if char in GITHUB_DESTINATION_SPACES
                ]
            else:
                positions = [
                    i for i, char in enumerate(self.text) if ord(char) <= 32 or ord(char) == 127
                ]
            positions.append(len(self.text))
            self.whitespace[github] = positions
        return self.whitespace[github]

    def tail(self, end: int, *, reference: bool, github: bool) -> int | None:
        """Reuse accepted and refused tail evaluations for an identical destination end."""
        key = (reference, github, end)
        if key not in self.tails:
            self.tails[key] = markdown_component_tail(
                self.github_tail_text if github else self.text,
                end,
                reference=reference,
                github=github,
            )
        return self.tails[key]


@dataclass
class MarkdownComponentWork:
    """Remember component comparisons across the document's two readings."""

    inline_differs: bool = False
    definition_differs: bool = False
    definition_differences: set[int] = dataclass_field(default_factory=set)
    alternate_layout: MarkdownLinkLayout | None = None
    spans: dict[tuple[int, str], MarkdownSpanWork] = dataclass_field(default_factory=dict)

    @property
    def needs_alternate_reading(self) -> bool:
        """Return whether a component comparison already selected both readings."""
        return self.inline_differs or self.definition_differs

    def for_span(self, text: str, first_line: int) -> MarkdownSpanWork:
        """Resolve a span once before scanning its candidates."""
        key = (first_line, text)
        if key not in self.spans:
            self.spans[key] = MarkdownSpanWork(text, first_line)
        return self.spans[key]


def markdown_link_component(
    text: str,
    opening: int,
    closing: int,
    closes: dict[int, int],
    whitespace: list[int] | None,
    line_start: int | None = None,
    *,
    github: bool = False,
    work: MarkdownSpanWork | None = None,
    include_empty_inline: bool = False,
    overdeep_parentheses: set[int] | None = None,
) -> tuple[int, int, int] | None:
    """Return consumed end and raw target indices for a complete link component."""
    component = closing + 1
    if component >= len(text) or text[component] not in "(:":
        return None
    is_reference = text[component] == ":"
    if is_reference and (
        line_start is None
        or opening - line_start > 3
        or text[line_start:opening] not in ("", " ", "  ", "   ")
    ):
        return None
    index = (
        github_markdown_link_space(text, component + 1, reference=is_reference)
        if github
        else markdown_link_space(text, component + 1)
    )
    if index < 0 or index >= len(text):
        return None
    if include_empty_inline and not is_reference and index < len(text) and text[index] == ")":
        return index + 1, index, index
    active_work = work if work is not None else MarkdownSpanWork(text)
    if text[index] != "<" and (whitespace is None or github):
        whitespace = active_work.destination_spaces(github=github)
    if github:
        destination = github_markdown_link_destination(
            text, index, closes, whitespace, reference_boundary=is_reference
        )
    else:
        destination = markdown_link_destination(
            text, index, closes, whitespace or [], overdeep_parentheses=overdeep_parentheses
        )
    if destination is None:
        return None
    end, target_start, target_end = destination
    component_end = active_work.tail(end, reference=is_reference, github=github)
    return None if component_end is None else (component_end, target_start, target_end)


def markdown_reference_label(text: str, opening: int, closing: int) -> str | None:
    """Normalize a bounded label, preserving literal escapes and rejecting brackets."""
    if not 1 <= closing - opening - 1 <= 999:
        return None
    index = opening + 1
    while index < closing:
        if text[index] == "\\" and index + 1 < closing and text[index + 1] in ASCII_PUNCTUATION:
            index += 2
            continue
        if text[index] in "[]":
            return None
        index += 1
    label = re.sub(r"[ \t\r\n]+", " ", text[opening + 1 : closing].casefold()).strip(" ")
    return label or None


def markdown_definition_labels(
    spans: list[list[tuple[int, str]]], active_lines: set[int]
) -> set[str]:
    """Collect lookup labels only from contextual definitions, not raw inventory."""
    labels: set[str] = set()
    for span in spans:
        if not any(line_number in active_lines for line_number, _line in span):
            continue
        text = "\n".join(line for _, line in span)
        starts: list[int] = []
        offset = 0
        for _, line in span:
            starts.append(offset)
            offset += len(line) + 1
        pairs, _closes = markdown_delimiter_pairs(text)
        for opening, closing in pairs:
            if text[closing + 1 : closing + 2] != ":":
                continue
            line_index = bisect_right(starts, opening) - 1
            line_start = starts[line_index]
            if (
                span[line_index][0] not in active_lines
                or opening - line_start > 3
                or text[line_start:opening] not in ("", " ", "  ", "   ")
            ):
                continue
            label = markdown_reference_label(text, opening, closing)
            if label is not None:
                labels.add(label)
    return labels


def markdown_reference_use_end(
    text: str,
    opening: int,
    closing: int,
    bracket_closes: dict[int, int],
    reference_labels: set[str],
) -> int | None:
    """Recognize reference activity without duplicating definition target emission."""
    if not reference_labels:
        return None
    following = closing + 1
    if text[following : following + 2] == "[]":
        label = markdown_reference_label(text, opening, closing)
        return following + 2 if label in reference_labels else None
    if following in bracket_closes:
        label_end = bracket_closes[following]
        label = markdown_reference_label(text, following, label_end)
        if label is not None:
            # A valid explicit label blocks shortcut fallback even when unknown.
            return label_end + 1 if label in reference_labels else None
    label = markdown_reference_label(text, opening, closing)
    return following if label in reference_labels else None


def markdown_link_candidates(
    text: str,
    starts: list[int],
    whitespace: list[int] | None,
    reference_labels: set[str] | None = None,
    definition_starts: set[int] | None = None,
    *,
    include_empty_inline: bool = False,
    authoring_tokens: list[tuple[int, int]] | None = None,
    verified_definition_openings: set[int] | None = None,
    github: bool = False,
    work: MarkdownComponentWork | None = None,
    span_work: MarkdownSpanWork | None = None,
    compare_readings: bool = False,
    delimiters: tuple[list[tuple[int, int]], dict[int, int]] | None = None,
    definition_openings: set[int] | None = None,
) -> list[tuple[int, int, int, int]]:
    """Scan inline labels while keeping destinations and definitions literal.

    Each accepted candidate records its opening, consumed end and raw target
    bounds. Raw parentheses retain their destination grammar. Code spans only
    control brackets in inline text, never backticks inside accepted components.
    """
    overdeep_parentheses: set[int] | None = (
        set() if authoring_tokens is not None or verified_definition_openings is not None else None
    )
    active_span = span_work if span_work is not None else MarkdownSpanWork(text)
    raw_labels, closes = (
        markdown_delimiter_pairs(text, overdeep_parentheses=overdeep_parentheses)
        if delimiters is None or overdeep_parentheses is not None
        else delimiters
    )
    definitions = {
        opening: closing
        for opening, closing in raw_labels
        if text[closing + 1 : closing + 2] == ":"
        and (verified_definition_openings is None or opening in verified_definition_openings)
    }
    code_ends = markdown_code_span_ends(text)
    html_ends = markdown_html_token_ends(text, pinned_authoring=authoring_tokens is not None)
    reference_labels = reference_labels or set()
    bracket_closes = dict(raw_labels) if reference_labels else {}
    # Each frame records its candidate and visible-link checkpoints. Successful
    # images contain label links; no child needs to rescan all ancestor frames.
    brackets: list[tuple[int, int, int, bool]] = []
    candidates: list[tuple[int, int, int, int]] = []
    visible_links = 0
    index = 0
    while index < len(text):
        character = text[index]
        if character == "\\" and index + 1 < len(text) and text[index + 1] in ASCII_PUNCTUATION:
            index += 2
            continue
        if character == "`":
            if index in code_ends:
                index = code_ends[index]
            else:
                index += 1
                while index < len(text) and text[index] == "`":
                    index += 1
            continue
        if character == "<" and authoring_tokens is not None:
            autolink = MARKDOWN_ANGLE_AUTOLINK.match(text, index)
            if autolink is not None:
                # The pinned grammar permits this autolink inside an enclosing link.
                index = autolink.end()
                continue
        if character == "<" and index in html_ends:
            end = html_ends[index]
            if authoring_tokens is not None:
                authoring_tokens.append((index, end))
            index = end
            continue
        opening = index
        closing = definitions.get(index) if character == "[" else None
        if closing is not None:
            line_start = starts[bisect_right(starts, opening) - 1]
            # Paragraph lookalikes stay inline; their apparent titles can
            # contain real links that definition consumption would hide.
            if definition_starts is None or line_start in definition_starts:
                component = markdown_link_component(
                    text,
                    opening,
                    closing,
                    closes,
                    whitespace,
                    line_start,
                    overdeep_parentheses=overdeep_parentheses,
                    github=github,
                    work=active_span,
                )
                if compare_readings and work is not None and not work.needs_alternate_reading:
                    alternate = markdown_link_component(
                        text,
                        opening,
                        closing,
                        closes,
                        None,
                        line_start,
                        github=True,
                        work=active_span,
                    )
                    work.definition_differs = component != alternate
                if component is not None:
                    end, target_start, target_end = component
                    candidates.append((opening, end, target_start, target_end))
                    if definition_openings is not None:
                        definition_openings.add(opening)
                    index = end
                    continue
        if character == "[":
            brackets.append(
                (
                    index,
                    len(candidates),
                    visible_links,
                    markdown_link_opening_is_image(text, index),
                )
            )
        elif character == "]" and brackets:
            opening, candidate_checkpoint, link_checkpoint, is_image = brackets.pop()
            if not is_image and visible_links != link_checkpoint:
                # A rendered link in this label leaves the outer syntax literal.
                index += 1
                continue
            component = None
            if text[index + 1 : index + 2] == "(":
                component = markdown_link_component(
                    text,
                    opening,
                    index,
                    closes,
                    whitespace,
                    None,
                    github=github,
                    work=active_span,
                    include_empty_inline=include_empty_inline,
                    overdeep_parentheses=overdeep_parentheses,
                )
                if compare_readings and work is not None and not work.needs_alternate_reading:
                    alternate = markdown_link_component(
                        text,
                        opening,
                        index,
                        closes,
                        None,
                        None,
                        github=True,
                        work=active_span,
                    )
                    work.inline_differs = component != alternate
            reference_end = (
                markdown_reference_use_end(text, opening, index, bracket_closes, reference_labels)
                if component is None
                else None
            )
            if component is not None or reference_end is not None:
                if is_image:
                    del candidates[candidate_checkpoint:]
                    visible_links = link_checkpoint
                else:
                    visible_links += 1
                if component is not None:
                    end, target_start, target_end = component
                    candidates.append((opening, end, target_start, target_end))
                    index = end
                else:
                    assert reference_end is not None
                    index = reference_end
                continue
        index += 1
    return candidates


_AUTHORING_TABLE_DELIMITER = re.compile(r":?-+:?")
_AUTHORING_COMMENT_SPACE = re.compile(r"[ \t\n\f\r]*")


def authoring_frontmatter_boundary(rows: Iterable[str]) -> tuple[int, int]:
    """Return the row count and text offset of the independently recognized header."""
    remaining = iter(rows)
    opener = next(remaining, "")
    if line_body(opener) != "---":
        return 0, 0
    offset = len(opener)
    alternate = (0, 0)
    for number, row in enumerate(remaining, 2):
        offset += len(row)
        line = line_body(row)
        if line == "---":
            return number, offset
        if line == "..." and alternate == (0, 0):
            alternate = number, offset
    return alternate


def rendered_phrase_source(source: str) -> tuple[bytes, int]:
    """Neutralize only the leading metadata while preserving original byte positions."""
    unmarked = source.removeprefix("\ufeff")
    row_count, end = authoring_frontmatter_boundary(
        support.iter_markdown_lines(unmarked, keepends=True)
    )
    if not row_count:
        return source.encode("utf-8"), 0
    prefix = unmarked[:end].encode("utf-8")
    blank = re.sub(rb"[^\r\n]+", lambda run: b" " * len(run[0]), prefix)
    bom = b"\xef\xbb\xbf" if len(unmarked) != len(source) else b""
    return b"".join((bom, blank, unmarked[end:].encode("utf-8"))), row_count


def authoring_html_kind(
    payload: str, *, inline: bool = False
) -> Literal["raw-html", "invalid-comment"] | None:
    """Allow only a complete whitespace-separated payload of valid HTML comments."""
    offset = _AUTHORING_COMMENT_SPACE.match(payload)
    assert offset is not None
    start = offset.end()
    while start < len(payload):
        if not payload.startswith("<!--", start):
            return "raw-html"
        if inline and payload.endswith("-->", start + 4):
            # The inline lexer already selected the complete token. An
            # earlier ineligible closer is part of this token's body.
            close = len(payload) - 3
        else:
            close = payload.find("-->", start + 4)
        if close < 0:
            return "invalid-comment"
        body = payload[start + 4 : close]
        if (
            body.startswith((">", "->"))
            or body.endswith("<!-")
            or "<!--" in body
            or "-->" in body
            or "--!>" in body
        ):
            return "invalid-comment"
        following = _AUTHORING_COMMENT_SPACE.match(payload, close + 3)
        assert following is not None
        start = following.end()
    return None


def authoring_preview(payload: str) -> str:
    """Keep only one physical source row and escape unsafe display characters."""
    first_row = payload.partition("\n")[0]
    visible = "".join(
        character if character.isprintable() else ascii(character)[1:-1]
        for character in first_row[:60]
    )
    return visible if len(first_row) <= 60 and len(visible) <= 60 else visible[:57] + "..."


def authoring_table_cells(row: str) -> list[tuple[int, int]]:
    """Locate original table operands, including cells discarded by rendering."""
    cells: list[tuple[int, int]] = []
    first = len(row) - len(row.lstrip(" \t"))
    start = content_start = first
    for delimiter in re.finditer(r"(?<!\\)\|", row[first:]):
        end = first + delimiter.start()
        if end > first:
            cells.append((start, end))
        start = content_start = end + 1
        while content_start < len(row) and row[content_start] in " \t\v\f":
            content_start += 1
    if content_start < len(row):
        cells.append((start, len(row)))
    return cells


def authoring_table_delimiter_columns(row: str) -> int:
    """Count well-formed markers after the block reader checks their owner."""
    if "-" not in row:
        return 0
    markers = row.lstrip(" \t").rstrip(" \t\v\f").removeprefix("|").removesuffix("|").split("|")
    if len(markers) > 65535 or any(
        _AUTHORING_TABLE_DELIMITER.fullmatch(marker.strip(" \t\v\f")) is None for marker in markers
    ):
        return 0
    return len(markers)


def authoring_inline_spans(
    span: list[tuple[int, str]], boundaries: dict[int, AuthoringInlineBoundary]
) -> Iterator[list[tuple[int, int, str]]]:
    """Split verified table cells without joining them to other inline blocks."""
    current: list[tuple[int, int, str]] = []
    for line, source in span:
        boundary = boundaries.get(line)
        if boundary in {"table-header", "table-delimiter", "table-row"}:
            if current:
                yield current
                current = []
            if boundary != "table-delimiter":
                for left, right in authoring_table_cells(source):
                    yield [(line, left, source[left:right])]
        else:
            current.append((line, 0, source))
    if current:
        yield current


def authoring_inline_findings(
    span: list[tuple[int, int, str]],
    reference_labels: set[str],
) -> Iterator[tuple[int, int, str]]:
    """Find recognized inline HTML outside literal Markdown syntax and link metadata."""
    source = "\n".join(text for _, _, text in span)
    if "<" not in source:
        return
    starts: list[int] = []
    offset = 0
    for _row, _column, content in span:
        starts.append(offset)
        offset += len(content) + 1
    whitespace = [
        index
        for index, character in enumerate(source)
        if ord(character) <= 32 or ord(character) == 127
    ]
    whitespace.append(len(source))
    tokens: list[tuple[int, int]] = []
    markdown_link_candidates(
        source,
        starts,
        whitespace,
        reference_labels,
        set(),
        include_empty_inline=True,
        authoring_tokens=tokens,
    )
    for token_start, token_end in tokens:
        line_index = bisect_right(starts, token_start) - 1
        row, column, _content = span[line_index]
        yield row, column + token_start - starts[line_index], source[token_start:token_end]


def find_raw_html(path: str, source: str) -> tuple[RawHtmlFinding, ...]:
    """Check original Markdown authoring independently of rendered phrase matches."""
    if "<" not in source:
        return ()
    all_rows = markdown_lines(source.removeprefix("\ufeff"))
    first_row, _ = authoring_frontmatter_boundary(all_rows)
    rows = all_rows[first_row:]
    body = "\n".join(rows)
    findings: list[RawHtmlFinding] = []

    def record(row: int, column: int, payload: str, *, inline: bool = False) -> None:
        kind = authoring_html_kind(payload, inline=inline)
        if kind is None:
            return
        if len(findings) >= 8192:
            raise RawHtmlInspectionError("too many raw HTML findings")
        findings.append(
            RawHtmlFinding(path, first_row + row, column + 1, kind, authoring_preview(payload))
        )

    try:
        columns: dict[int, int] = {}
        boundaries: dict[int, AuthoringInlineBoundary] = {}
        table_paragraphs: list[range] = []
        initial_hidden = markdown_indented_code_lines(
            body,
            include_indented=False,
            content_columns=columns,
            authoring_blocks=[],
            authoring_boundaries=boundaries,
            authoring_table_paragraphs=table_paragraphs,
        )
        # When native table promotion takes a paragraph, reference-looking
        # rows in the table and its preceding paragraph stay literal text.
        initial_hidden.update(
            row
            for row, boundary in boundaries.items()
            if boundary in {"table-header", "table-delimiter", "table-row"}
        )
        for paragraph in table_paragraphs:
            initial_hidden.update(paragraph)
        initial_spans = markdown_live_link_spans(
            body,
            MARKDOWN_FENCE_CONTEXT,
            initial_hidden,
            content_columns=columns,
            authoring_boundaries=boundaries,
        )
        definition_ends = markdown_reference_definition_ends(initial_spans, verify_labels=True)
        columns.clear()
        boundaries.clear()
        active_definitions: set[int] = set()
        blocks: list[list[tuple[int, int]]] = []
        hidden = markdown_indented_code_lines(
            body,
            definition_ends,
            active_definitions=active_definitions,
            content_columns=columns,
            authoring_blocks=blocks,
            authoring_boundaries=boundaries,
        )
        reference_labels = markdown_definition_labels(initial_spans, active_definitions)
        for opening in active_definitions:
            hidden.update(range(opening, definition_ends[opening] + 1))
        for block in blocks:
            parts = [markdown_source_content(rows[row - 1], margin) for row, margin in block]
            row = block[0][0]
            column = len(rows[row - 1]) - len(parts[0].lstrip(" \t"))
            record(row, column, "\n".join(parts).lstrip(" \t"))

        for span in markdown_live_link_spans(
            body,
            MARKDOWN_FENCE_CONTEXT,
            hidden,
            content_columns=columns,
            authoring_boundaries=boundaries,
        ):
            original_offsets = {row: len(rows[row - 1]) - len(content) for row, content in span}
            for inline_span in authoring_inline_spans(span, boundaries):
                for row, column, payload in authoring_inline_findings(
                    inline_span, reference_labels
                ):
                    original_column = original_offsets[row] + column
                    if rows[row - 1][original_column : original_column + 1] != "<":
                        raise RawHtmlInspectionError("an HTML token has no verified source column")
                    record(row, original_column, payload, inline=True)
    except RawHtmlInspectionError as error:
        findings.append(RawHtmlFinding(path, 1, 1, "inspection-error", str(error)))
    return tuple(sorted(findings, key=lambda finding: (finding.line, finding.column)))


type MarkdownLinkOccurrence = tuple[int, int, bool, str]


def iter_markdown_span_targets(
    span: list[tuple[int, str]],
    reference_labels: set[str] | None,
    definition_lines: set[int] | None,
    *,
    github: bool = False,
    work: MarkdownComponentWork | None = None,
    compare_readings: bool = False,
    source_lines: list[str] | None = None,
    line_endings: list[str] | None = None,
) -> Iterator[MarkdownLinkOccurrence]:
    """Yield candidates in physical source coordinates for extraction or comparison."""
    text = "\n".join(line for _, line in span)
    if "[" not in text:
        return
    starts: list[int] = []
    offset = 0
    for _, line in span:
        starts.append(offset)
        offset += len(line) + 1
    definition_starts = (
        None
        if definition_lines is None
        else {
            start for start, (line, _) in zip(starts, span, strict=True) if line in definition_lines
        }
    )
    definition_openings: set[int] = set()
    candidates = markdown_link_candidates(
        text,
        starts,
        None,
        reference_labels,
        definition_starts,
        github=github,
        work=work,
        span_work=work.for_span(text, span[0][0]) if work is not None else None,
        compare_readings=compare_readings,
        definition_openings=definition_openings,
    )
    consumed_until = 0
    for opening, end, target_start, target_end in sorted(candidates):
        if opening < consumed_until:
            continue
        if markdown_link_opening_is_image(text, opening):
            continue
        line_index = bisect_right(starts, opening) - 1
        line_number, content = span[line_index]
        column = opening - starts[line_index]
        if source_lines is not None:
            # The non-space suffix retains its physical offset even after a partial tab.
            column += len(source_lines[line_number - 1]) - len(content)
        is_definition = opening in definition_openings
        target = text[target_start:target_end]
        if github and line_endings is not None and "\n" in target:
            first_target_line = bisect_right(starts, target_start) - 1
            pieces = target.split("\n")
            original_endings = (
                line_endings[span[first_target_line + i][0] - 1] for i in range(len(pieces) - 1)
            )
            target = (
                "".join(
                    piece + ending
                    for piece, ending in zip(pieces[:-1], original_endings, strict=True)
                )
                + pieces[-1]
            )
        yield line_number, column, is_definition, target
        consumed_until = end


def markdown_span_link_occurrences(
    span: list[tuple[int, str]],
    reference_labels: set[str] | None,
    definition_lines: set[int] | None,
    *,
    github: bool = False,
    work: MarkdownComponentWork | None = None,
    compare_readings: bool = False,
    source_lines: list[str] | None = None,
    line_endings: list[str] | None = None,
) -> list[MarkdownLinkOccurrence]:
    """Collect the source occurrences for a selected reading."""
    return list(
        iter_markdown_span_targets(
            span,
            reference_labels,
            definition_lines,
            github=github,
            work=work,
            compare_readings=compare_readings,
            source_lines=source_lines,
            line_endings=line_endings,
        )
    )


def markdown_link_targets_from_text(
    text: str, *, fence_context: str = MARKDOWN_FENCE_CONTEXT
) -> tuple[tuple[int, str], ...]:
    """Preserve the supported CommonMark and GitHub component occurrences."""
    work = MarkdownComponentWork()
    source_lines = markdown_lines(text)
    line_endings = re.findall(r"\r\n|\r|\n", text)

    alternate_probe: dict[
        int, tuple[list[MarkdownLinkOccurrence], Iterator[MarkdownLinkOccurrence]]
    ] = {}

    def read(*, github: bool) -> list[MarkdownLinkOccurrence]:
        reference_labels: set[str] = set()
        definition_lines: set[int] = set()
        spans = markdown_link_spans(
            text,
            fence_context,
            reference_labels,
            definition_lines,
            github=github,
            work=work,
            compare_link_layout=not github,
        )
        alternate = None if github else work.alternate_layout
        shared: set[int] = set()
        if (
            alternate is not None
            and alternate.reference_labels == reference_labels
            and alternate.definition_lines == definition_lines
        ):
            alternate_by_row = {span[0][0]: span for span in alternate.spans}
            shared = {span[0][0] for span in spans if alternate_by_row.get(span[0][0]) == span}
        results = []
        for span in spans:
            row = span[0][0]
            if github and row in alternate_probe:
                targets, remaining = alternate_probe[row]
                targets.extend(remaining)
            else:
                targets = markdown_span_link_occurrences(
                    span,
                    reference_labels,
                    definition_lines,
                    github=github,
                    work=work,
                    compare_readings=not github and (alternate is None or row in shared),
                    source_lines=source_lines,
                    line_endings=line_endings,
                )
            results.append(targets)

        if alternate is not None and not work.needs_alternate_reading:
            # Compare only changed span inputs. A harmless change in layout
            # should not start a second full extraction.
            def probe(layout: MarkdownLinkLayout) -> Iterator[MarkdownLinkOccurrence]:
                for span in layout.spans:
                    first_row = span[0][0]
                    if first_row in shared or not any("[" in row for _, row in span):
                        continue
                    remaining = iter_markdown_span_targets(
                        span,
                        layout.reference_labels,
                        layout.definition_lines,
                        github=True,
                        work=work,
                        source_lines=source_lines,
                        line_endings=line_endings,
                    )
                    prefix: list[MarkdownLinkOccurrence] = []
                    alternate_probe[first_row] = (prefix, remaining)
                    for target in remaining:
                        prefix.append(target)
                        yield target

            original_targets = (
                target
                for span, targets in zip(spans, results, strict=True)
                if span[0][0] not in shared
                for target in targets
            )
            work.inline_differs = any(
                original != candidate
                for original, candidate in zip_longest(original_targets, probe(alternate))
            )
        return [target for targets in results for target in targets]

    common = read(github=False)
    if not work.needs_alternate_reading:
        return tuple((line, target) for line, _, _, target in common)
    occurrences = dict.fromkeys(common + read(github=True))
    return tuple(
        (line, target) for line, _, _, target in sorted(occurrences, key=lambda item: item[:3])
    )


def normalize_markdown_target(target: str) -> str:
    """Strip Markdown angle brackets from a link target."""
    if target.startswith("<") and target.endswith(">"):
        return target[1:-1]
    return target


MARKDOWN_DESTINATION_ESCAPE_RE = re.compile(
    r"\\["
    + re.escape(ASCII_PUNCTUATION)
    + r"]|&(?:#[xX][0-9a-fA-F]{1,6}|#[0-9]{1,7}|[A-Za-z][A-Za-z0-9]{1,31});"
)


def decode_markdown_destination(target: str) -> str:
    """Decode one layer of destination escapes without changing source identities.

    Match bounded, complete references before URL parsing. Substitutions are not
    rescanned: escaped ampersands, entity-produced backslashes and nested entities
    remain literal. Percent decoding belongs to the later URI/path layer.
    """

    def decode_match(match: re.Match[str]) -> str:
        """Decode one punctuation escape or strict character reference."""
        token = match.group(0)
        if token.startswith("\\"):
            return token[1:]
        if not token.startswith("&#"):
            return html5.get(token[1:], token)
        numeric = token[2:-1]
        codepoint = int(numeric[1:], 16) if numeric[:1] in {"x", "X"} else int(numeric)
        if codepoint == 0 or codepoint > 0x10FFFF or 0xD800 <= codepoint <= 0xDFFF:
            return "\ufffd"
        # HTML numeric replacements include C1 mappings. Python's HTML decoder
        # also drops some valid scalars; destinations must preserve those scalars.
        return unescape(token) or chr(codepoint)

    return MARKDOWN_DESTINATION_ESCAPE_RE.sub(decode_match, target)


def split_markdown_destination(target: str) -> SplitResult:
    """Parse one decoded destination without losing literal whitespace characters."""
    target = decode_markdown_destination(target)
    # urlsplit removes these literal characters. Protect them until path decoding
    # so a distinct destination cannot collapse to an ordinary repository path.
    protected_target = re.sub(
        r"[\x00-\x20\x7f]", lambda match: f"%{ord(match.group(0)):02X}", target
    )
    return urlsplit(protected_target)


def resolve_relative_markdown_target(source_path: str, target: str) -> str | None:
    """Resolve a Markdown link target to a repository-relative path when local."""
    parsed = split_markdown_destination(target)
    if parsed.scheme or parsed.netloc or target.startswith("#"):
        return None
    if parsed.path == "":
        return None

    decoded_path = unquote(parsed.path)
    if decoded_path.startswith("/"):
        return None

    source_dir = posixpath.dirname(source_path)
    normalized_path = posixpath.normpath(posixpath.join(source_dir, decoded_path))
    if normalized_path == "." or normalized_path.startswith("../") or normalized_path == "..":
        return None
    return normalized_path


def protected_guide_reference_findings(
    *, repo_root: Path, obligation: ProtectedGuideReferenceObligation
) -> tuple[ProtectedGuideReferenceFinding, ...]:
    """Match declared references with bounded input and the shared fence grammar."""
    try:
        path = support.resolve_repo_path(repo_root, obligation.path)
        text = read_repository_text(
            path,
            repo_root,
            maximum_bytes=MAXIMUM_INPUT_BYTES,
            preserve_newlines=obligation.reference_kind == "markdown-relative-link",
        )
    except support.TemplateSyncMaterializationError as error:
        if not isinstance(error.__cause__, OSError):
            raise
        io_error = error.__cause__
        return (
            ProtectedGuideReferenceFinding(
                path=obligation.path,
                line_number=0,
                contract_key=obligation.key,
                reference_kind=obligation.reference_kind,
                target=f"Unable to read protected guide: {support.os_error_summary(io_error)}",
                target_path=obligation.target_path,
                target_modules=obligation.target_modules,
            ),
        )
    return _protected_guide_reference_findings_from_text(obligation, text)


def _protected_guide_reference_findings_from_text(
    obligation: ProtectedGuideReferenceObligation, text: str
) -> tuple[ProtectedGuideReferenceFinding, ...]:
    matches: list[tuple[int, str]] = []
    if obligation.reference_kind == "markdown-relative-link":
        for line_number, target in markdown_link_targets_from_text(text):
            if resolve_relative_markdown_target(obligation.path, target) == obligation.target_path:
                matches.append((line_number, target))
    else:
        for line_number, line in lines_outside_markdown_fences(
            text,
            fence_context=MARKDOWN_FENCE_CONTEXT,
            markdown_document=True,
            consume_initial_bom=True,
        ):
            matches.extend((line_number, token) for token in obligation.tokens if token in line)
    return tuple(
        ProtectedGuideReferenceFinding(
            path=obligation.path,
            line_number=line_number,
            contract_key=obligation.key,
            reference_kind=obligation.reference_kind,
            target=target,
            target_path=obligation.target_path,
            target_modules=obligation.target_modules,
        )
        for line_number, target in matches
    )


def validate_contracts(
    *,
    mode: str,
    repo_root: Path,
    contracts: tuple[InstructionContract, ...],
    protected_guide_section_obligations: tuple[ProtectedGuideSectionObligation, ...] = (),
    protected_guide_reference_obligations: tuple[ProtectedGuideReferenceObligation, ...] = (),
    included_modules: set[str] | None = None,
    protected_decisions: tuple[support.ProtectedFileDecision, ...] = (),
    waivers: tuple[InstructionContractWaiver, ...] = (),
    protected_guide_waivers: tuple[support.ProtectedGuideContractWaiver, ...] = (),
    warnings: tuple[str, ...] = (),
    required_phrase_mode: RequiredPhraseMode = "structural",
    observed_claude_digests: dict[str, str | None] | None = None,
) -> InstructionContractReport:
    """Validate contracts and optionally bind CLAUDE exceptions to consistent inputs."""

    def observe_claude_digest(path: str, text: str | None) -> bool:
        if (
            observed_claude_digests is None
            or path.rsplit("/", 1)[-1] != "CLAUDE.md"
            or path not in observed_claude_digests
        ):
            return False
        digest = "absent" if text is None else hashlib.sha256(text.encode("utf-8")).hexdigest()
        previous = observed_claude_digests[path]
        if previous is not None and previous != digest:
            raise InstructionContractValidationError(
                f"{path}: content changed during instruction-contract validation."
            )
        observed_claude_digests[path] = digest
        return True

    phrase_mode = parse_required_phrase_mode(required_phrase_mode)
    rendered_parser: (
        tuple[support.RenderedPhraseRuntime, support.RenderedNativeTreeAccess] | None
    ) = None
    phrase_diagnostics: list[RenderedPhraseDiagnostic] = []
    authoring_findings: list[RawHtmlFinding] = []
    if phrase_mode == "rendered":
        try:
            runtime = support.load_rendered_phrase_runtime()
            rendered_parser = runtime, support.RenderedNativeTreeAccess(runtime)
        except support.RenderedPhrasePrerequisiteError as error:
            phrase_diagnostics.append(RenderedPhraseDiagnostic(None, str(error)))
    checked_contracts: list[InstructionContract] = []
    skipped_contracts: list[SkippedContract] = []
    missing_files: list[MissingFile] = []
    missing_anchors: list[MissingAnchor] = []
    stale_protected_guide_sections: list[StaleProtectedGuideSection] = []
    stale_protected_guide_references: list[ProtectedGuideReferenceFinding] = []
    applied_waivers: list[InstructionContractWaiver] = []
    applied_protected_guide_waivers: list[support.ProtectedGuideContractWaiver] = []
    authorized_removals: list[AuthorizedRemoval] = []
    active_imports: list[ActiveClaudeImport] = []
    report_warnings = list(warnings)
    tracked_local_memory, tracked_inventory_applicable = tracked_claude_local_memory(repo_root)
    if not tracked_inventory_applicable:
        report_warnings.append(
            "Tracked Claude local memory: N/A; the validation root has no .git marker."
        )

    for contract in contracts:
        if included_modules is not None and not set(contract.requires_modules).issubset(
            included_modules
        ):
            skipped_contracts.append(
                SkippedContract(
                    path=contract.path,
                    requires_modules=contract.requires_modules,
                )
            )
            continue

        is_claude = contract.path.rsplit("/", 1)[-1] == "CLAUDE.md"
        source = read_instruction_file(repo_root, contract.path, preserve_newlines=True)
        if source is None:
            observe_claude_digest(contract.path, None)
            authorized_removal = authorized_removal_for(protected_decisions, contract.path)
            if authorized_removal is not None:
                authorized_removals.append(authorized_removal)
            else:
                missing_files.append(MissingFile(path=contract.path))
            continue

        checked_contracts.append(contract)
        authoring_findings.extend(find_raw_html(contract.path, source))
        text = source.replace("\r\n", "\n").replace("\r", "\n")
        loaded = None
        loaded_required_text = None
        original_row_offset = 0
        if is_claude:
            observe_claude_digest(contract.path, text)

            def report_import_limit(reason: str, path: str = contract.path) -> None:
                report_warnings.append(
                    f"{path!r}: {reason} Used the conservative Claude import scan."
                )

            active_imports.extend(
                active_claude_imports(
                    contract.path,
                    source,
                    on_limit=report_import_limit,
                )
            )
            loaded = support.prepare_claude_import_source(source)
            if loaded.frontmatter_end is not None:
                report_warnings.append(f"Claude frontmatter was removed from {contract.path!r}.")
                loaded_required_text = loaded.text
                prefix = source.removeprefix("\ufeff")[: loaded.frontmatter_end]
                # The loader pads consumed LF bytes. Bare CR still counts as an original row.
                original_row_offset = prefix.count("\r") - prefix.count("\r\n")
        heading_text = phrase_text = ""
        captured_original = captured_selected = None
        if contract.required_headings or contract.required_phrases:
            fold_phrase_wrapping = any(
                section.required_table_columns and section_applies(section, included_modules)
                for section in contract.required_sections
            )
            if loaded_required_text is None:
                if fold_phrase_wrapping:
                    heading_text, phrase_text = required_anchor_inputs(
                        text, fold_phrase_wrapping=True
                    )
                else:
                    heading_text, phrase_text = required_anchor_inputs(text)
            else:
                if rendered_parser is not None and contract.required_phrases:
                    captured_selected = capture_reusable_anchor_origins(loaded_required_text)
                    first = next(support.iter_markdown_lines(source.removeprefix("\ufeff")), "")
                    if first != "---":
                        captured_original = capture_reusable_anchor_origins(source)
                heading_text, phrase_text = required_anchor_inputs(
                    loaded_required_text,
                    original=text,
                    original_row_offset=original_row_offset,
                    captured_original=captured_original,
                    captured_selected=captured_selected,
                    fold_phrase_wrapping=fold_phrase_wrapping,
                )
        missing_rendered_phrases: set[str] = set()
        if rendered_parser is not None and contract.required_phrases:
            try:
                # Check this before opening the native tree. A structural
                # hit needs only the already-verified prerequisites.
                phrases = tuple(dict.fromkeys(contract.required_phrases))
                available = 64 * MAXIMUM_INPUT_BYTES - len(phrases) * (1 + len(phrase_text))
                if available < 0:
                    raise support.RenderedPhraseEvidenceError(
                        "literal phrase matching exceeds its work limit"
                    )
                misses = tuple(phrase for phrase in phrases if phrase not in phrase_text)
                if misses:
                    runtime, access = rendered_parser
                    unverified_phrases: frozenset[str] = frozenset()
                    if loaded is not None and loaded.frontmatter_end is not None:
                        rendered_matches, unverified_phrases = match_claude_rendered_phrases(
                            runtime,
                            access,
                            source,
                            loaded,
                            misses,
                            maximum_comparison_bytes=available,
                            captured_original=captured_original,
                            captured_selected=captured_selected,
                        )
                    else:
                        projected, header_lines = rendered_phrase_source(source)
                        origins = read_policy_source_origins(
                            source, excluded_header_lines=header_lines
                        )
                        with support.open_rendered_native_tree(runtime, access, projected) as tree:
                            units = verified_rendered_policy_units(tree, origins)
                            rendered_matches = match_verified_rendered_phrases(
                                tree, origins, units, misses, "", maximum_comparison_bytes=available
                            )
                    if unverified_phrases:
                        phrase_diagnostics.append(
                            RenderedPhraseDiagnostic(
                                contract.path,
                                "original HTML placement cannot be verified for a required phrase",
                            )
                        )
                    missing_rendered_phrases = set(misses) - rendered_matches - unverified_phrases
            except (
                support.RenderedPhrasePrerequisiteError,
                support.RenderedPhraseEvidenceError,
            ) as error:
                phrase_diagnostics.append(RenderedPhraseDiagnostic(contract.path, str(error)))
            except InstructionContractValidationError as error:
                phrase_diagnostics.append(
                    RenderedPhraseDiagnostic(
                        contract.path, str(support.RenderedPhraseEvidenceError(str(error)))
                    )
                )
        for heading in contract.required_headings:
            if heading_is_present(heading_text, heading):
                continue
            waiver = find_waiver(waivers, contract.path, heading)
            if waiver is not None:
                applied_waivers.append(waiver)
            else:
                missing_anchors.append(
                    MissingAnchor(
                        path=contract.path,
                        anchor_type="heading",
                        anchor=heading,
                    )
                )
        for phrase in contract.required_phrases:
            if phrase_mode == "structural":
                if phrase in phrase_text:
                    continue
            elif phrase not in missing_rendered_phrases:
                continue
            waiver = find_waiver(waivers, contract.path, phrase)
            if waiver is not None:
                applied_waivers.append(waiver)
            else:
                missing_anchors.append(
                    MissingAnchor(
                        path=contract.path,
                        anchor_type="phrase",
                        anchor=phrase,
                    )
                )

        for anchor in section_failures(
            text,
            contract.required_sections,
            included_modules,
            required_text=loaded_required_text,
            original_row_offset=original_row_offset,
        ):
            waiver = find_waiver(waivers, contract.path, anchor)
            if waiver is not None:
                applied_waivers.append(waiver)
            else:
                missing_anchors.append(MissingAnchor(contract.path, "section content", anchor))

    if included_modules is not None:
        excluded_contract_paths = {item.path for item in skipped_contracts}
        missing_file_paths = {missing_file.path for missing_file in missing_files}
        authorized_removal_paths = {
            authorized_removal.path for authorized_removal in authorized_removals
        }
        for obligation in protected_guide_section_obligations:
            if obligation.path in excluded_contract_paths:
                continue
            if not protected_guide_obligation_applies(
                obligation.target_modules,
                included_modules,
            ):
                continue

            obligation_text = read_instruction_file(repo_root, obligation.path)
            observe_claude_digest(obligation.path, obligation_text)
            if obligation_text is None:
                authorized_removal = authorized_removal_for(
                    protected_decisions,
                    obligation.path,
                )
                if authorized_removal is not None:
                    if authorized_removal.path not in authorized_removal_paths:
                        authorized_removals.append(authorized_removal)
                        authorized_removal_paths.add(authorized_removal.path)
                elif obligation.path not in missing_file_paths:
                    missing_files.append(MissingFile(path=obligation.path))
                    missing_file_paths.add(obligation.path)
                continue

            scannable_text = strip_fenced_code_blocks(obligation_text, consume_initial_bom=True)
            stale_sections: list[StaleProtectedGuideSection] = []
            for heading in obligation.stale_headings:
                if heading_is_present(scannable_text, heading):
                    stale_sections.append(
                        StaleProtectedGuideSection(
                            path=obligation.path,
                            contract_key=obligation.key,
                            anchor_type="heading",
                            anchor=heading,
                            target_modules=obligation.target_modules,
                        )
                    )
            for phrase in obligation.stale_phrases:
                if phrase in scannable_text:
                    stale_sections.append(
                        StaleProtectedGuideSection(
                            path=obligation.path,
                            contract_key=obligation.key,
                            anchor_type="phrase",
                            anchor=phrase,
                            target_modules=obligation.target_modules,
                        )
                    )
            if not stale_sections:
                continue
            protected_guide_waiver = find_protected_guide_waiver(
                protected_guide_waivers,
                path=obligation.path,
                contract_key=obligation.key,
                target_modules=obligation.target_modules,
            )
            if protected_guide_waiver is not None:
                applied_protected_guide_waivers.append(protected_guide_waiver)
            else:
                stale_protected_guide_sections.extend(stale_sections)

        for reference_obligation in protected_guide_reference_obligations:
            if reference_obligation.path in excluded_contract_paths:
                continue
            if not protected_guide_obligation_applies(
                reference_obligation.target_modules, included_modules
            ):
                continue
            preserve_newlines = reference_obligation.reference_kind == "markdown-relative-link"
            reference_text = read_instruction_file(
                repo_root, reference_obligation.path, preserve_newlines=preserve_newlines
            )
            observed_text = reference_text
            if preserve_newlines and observed_text is not None:
                observed_text = observed_text.replace("\r\n", "\n").replace("\r", "\n")
            observed = observe_claude_digest(reference_obligation.path, observed_text)
            if reference_text is None:
                removal = authorized_removal_for(protected_decisions, reference_obligation.path)
                if removal is not None:
                    if removal.path not in authorized_removal_paths:
                        authorized_removals.append(removal)
                        authorized_removal_paths.add(removal.path)
                elif reference_obligation.path not in missing_file_paths:
                    missing_files.append(MissingFile(path=reference_obligation.path))
                    missing_file_paths.add(reference_obligation.path)
                continue
            if observed:
                reference_findings = _protected_guide_reference_findings_from_text(
                    reference_obligation, reference_text
                )
            else:
                reference_findings = protected_guide_reference_findings(
                    repo_root=repo_root, obligation=reference_obligation
                )
            if not reference_findings:
                continue
            reference_waiver = find_protected_guide_waiver(
                protected_guide_waivers,
                path=reference_obligation.path,
                contract_key=reference_obligation.key,
                target_modules=reference_obligation.target_modules,
                target_path=reference_obligation.target_path,
            )
            if reference_waiver is not None:
                applied_protected_guide_waivers.append(reference_waiver)
            else:
                stale_protected_guide_references.extend(reference_findings)

    unapplied_waiver_advisories: list[str] = []
    if mode == "downstream" and not phrase_diagnostics:
        applied_waiver_keys = {(waiver.path, waiver.anchor) for waiver in applied_waivers}
        for position, waiver in enumerate(waivers, start=1):
            if (waiver.path, waiver.anchor) in applied_waiver_keys:
                continue
            path = format_waiver_advisory_value(waiver.path)
            anchor = format_waiver_advisory_value(waiver.anchor)
            unapplied_waiver_advisories.append(
                f"Instruction contract waiver not applied in this check "
                f"(instruction_contract_waivers entry {position}): path={path}, anchor={anchor}"
            )

    return InstructionContractReport(
        mode=mode,
        contracts_checked=tuple(checked_contracts),
        skipped_contracts=tuple(skipped_contracts),
        missing_files=tuple(missing_files),
        missing_anchors=tuple(missing_anchors),
        stale_protected_guide_sections=tuple(stale_protected_guide_sections),
        stale_protected_guide_references=tuple(stale_protected_guide_references),
        applied_waivers=tuple(dict.fromkeys(applied_waivers)),
        applied_protected_guide_waivers=tuple(dict.fromkeys(applied_protected_guide_waivers)),
        authorized_removals=tuple(authorized_removals),
        warnings=tuple(report_warnings),
        active_claude_imports=tuple(active_imports),
        tracked_claude_local_memory=tracked_local_memory,
        tracked_claude_local_memory_inventory_applicable=tracked_inventory_applicable,
        required_phrase_mode=phrase_mode,
        rendered_phrase_diagnostics=tuple(phrase_diagnostics),
        raw_html_findings=tuple(authoring_findings),
        unapplied_waiver_advisories=tuple(unapplied_waiver_advisories),
    )


def print_report(report: InstructionContractReport) -> None:
    """Print a human-readable instruction contract report."""
    for warning in report.warnings:
        print(f"WARNING: {warning}")

    if report.has_failures:
        print("Instruction-contract validation failed.")
    elif report.applied_waivers or report.applied_protected_guide_waivers:
        print("Instruction-contract validation passed with waivers.")
    else:
        print("Instruction-contract validation passed.")

    print(f"Mode: {report.mode}")
    print(f"Contracts checked: {len(report.contracts_checked)}")

    if report.skipped_contracts:
        print("\nContracts skipped by downstream module selection:")
        for skipped_contract in report.skipped_contracts:
            print(
                f"  - {skipped_contract.path} "
                f"(requires: {', '.join(skipped_contract.requires_modules)})"
            )

    if report.missing_files:
        print("\nRequired instruction files absent without authorized removal:")
        for missing_file in report.missing_files:
            print(f"  - {missing_file.path}")

    if report.missing_anchors:
        print("\nMissing required anchors:")
        for missing_anchor in report.missing_anchors:
            print(
                f"  - {missing_anchor.path}: missing required "
                f"{missing_anchor.anchor_type}: {missing_anchor.anchor}"
            )
        if any(anchor.anchor_type == "phrase" for anchor in report.missing_anchors):
            if report.required_phrase_mode == "rendered":
                print(f"  {RENDERED_REQUIRED_PHRASE_EXPLANATION}")
            else:
                print(
                    "  A required phrase counts only in a plain paragraph or heading line that "
                    "starts at the left margin, is outside lists, block quotes, tables, and code, "
                    "and holds no <, [, ], or | character."
                )

    if report.rendered_phrase_diagnostics:
        print("\nRendered phrase validation errors:")
        for diagnostic in report.rendered_phrase_diagnostics:
            location = f"{diagnostic.path}: " if diagnostic.path is not None else ""
            print(f"  - {location}{diagnostic.message}")

    if report.raw_html_findings:
        print("\nRaw HTML authoring errors:")
        for finding in report.raw_html_findings:
            print(f"  - {finding.render()}")

    if report.stale_protected_guide_sections:
        print("\nStale protected-guide sections requiring owner review:")
        for stale_section in report.stale_protected_guide_sections:
            print(
                f"  - {stale_section.path}: {stale_section.contract_key}: stale "
                f"{stale_section.anchor_type}: {stale_section.anchor} "
                f"(target modules: {', '.join(stale_section.target_modules)})"
            )

    if report.stale_protected_guide_references:
        print("\nStale protected-guide references requiring owner review:")
        for reference in report.stale_protected_guide_references:
            print(
                f"  - {reference.path}:{reference.line_number}: {reference.contract_key}: "
                f"{reference.reference_kind}: {reference.target} "
                f"(target modules: {', '.join(reference.target_modules)})"
            )

    if report.active_claude_imports:
        print("\nActive Claude imports:")
        for active_import in report.active_claude_imports:
            print(f"  - {active_import.path}:{active_import.line}: @{active_import.target}")

    if report.tracked_claude_local_memory:
        print("\nTracked Claude local memory:")
        for local_memory in report.tracked_claude_local_memory:
            print(f"  - {local_memory.path}")

    if report.authorized_removals:
        print("\nAuthorized removals skipped:")
        for authorized_removal in report.authorized_removals:
            print(f"  - {authorized_removal.path}")
            print(f"    authorization_basis: {authorized_removal.authorization_basis}")
            print(f"    authorized_scope: {authorized_removal.authorized_scope}")
            print(f"    reason: {authorized_removal.reason}")

    if report.applied_waivers:
        print("\nInstruction contract waivers applied:")
        for waiver in report.applied_waivers:
            print(f"  - {waiver.path}: {waiver.anchor}")
            print(f"    reason: {waiver.reason}")
            print(f"    authorization_basis: {waiver.authorization_basis}")

    if report.applied_protected_guide_waivers:
        print("\nProtected guide contract waivers applied:")
        for protected_guide_waiver in report.applied_protected_guide_waivers:
            print(f"  - {protected_guide_waiver.path}: {protected_guide_waiver.contract_key}")
            if protected_guide_waiver.target_path is not None:
                print(f"    target_path: {protected_guide_waiver.target_path}")
            if protected_guide_waiver.target_module is not None:
                print(f"    target_module: {protected_guide_waiver.target_module}")
            if protected_guide_waiver.linked_local_override_path is not None:
                print(
                    "    linked_local_override_path: "
                    f"{protected_guide_waiver.linked_local_override_path}"
                )
            print(f"    reason: {protected_guide_waiver.reason}")
            print(f"    authorization_basis: {protected_guide_waiver.authorization_basis}")

    if report.unapplied_waiver_advisories:
        print("\nInstruction contract waiver advisories:")
        for advisory in report.unapplied_waiver_advisories:
            print(f"  - {advisory}")


def fail(message: str) -> NoReturn:
    """Print an error and exit non-zero."""
    print(f"ERROR: {message}", file=sys.stderr)
    raise SystemExit(1)


def file_digest(root: Path, path: str) -> str:
    """Bind a declaration to exact normalized UTF-8 content or an absent file."""
    text = read_instruction_file(root, path)
    return "absent" if text is None else hashlib.sha256(text.encode("utf-8")).hexdigest()
