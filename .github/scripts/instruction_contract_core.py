"""Shared bounded static instruction-contract validation engine."""

from __future__ import annotations

import hashlib
import json
import os
import posixpath
import re
import stat
import subprocess
import sys
import threading
import time
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Collection
from dataclasses import dataclass, replace
from html import unescape
from html.entities import html5
from itertools import pairwise
from pathlib import Path
from typing import Any, Literal, NoReturn, cast
from urllib.parse import SplitResult, unquote, urlsplit

import instruction_contract_support as support
from instruction_contract_support import (
    LIST_MARKER_RE,
    MARKDOWN_FENCE_CONTEXT,
    MarkdownFence,
    active_fence_content,
    consume_blockquote_prefix,
    expand_markdown_tabs,
    footnote_fence_rows,
    leading_policy_frontmatter_end,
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


CLAUDE_IMPORT_PATTERN = re.compile(
    r"(?m)(?<!\S)@(?P<target>(?!(?:claude|codex)(?=$|\s))[^\s<>]+)(?=$|\s)"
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


POLICY_HTML_BLOCK_START = re.compile(
    r"^ {0,3}</?(?:address|article|aside|base|basefont|blockquote|body|caption|center|col|"
    r"colgroup|dd|details|dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer|form|frame|"
    r"frameset|h[1-6]|head|header|hr|html|iframe|legend|li|link|main|menu|menuitem|nav|"
    r"noframes|ol|optgroup|option|p|param|search|section|summary|table|tbody|td|tfoot|th|"
    r"thead|title|tr|track|ul)(?=[ \t>]|/>|$)",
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


@dataclass(frozen=True)
class TrackedClaudeLocalMemory:
    """One exact-basename Claude local-memory path found in the Git index."""

    path: str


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


def read_instruction_file(repo_root: Path, relative_path: str) -> str | None:
    """Return instruction file text, or ``None`` when the file is absent."""
    path = support.resolve_repo_path(repo_root, relative_path)
    if not path.exists():
        return None
    if not path.is_file():
        raise InstructionContractValidationError(f"{relative_path} is not a regular file.")
    return read_repository_text(path, repo_root, maximum_bytes=MAXIMUM_INPUT_BYTES)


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


def strip_fenced_code_blocks(text: str) -> str:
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


def is_policy_thematic_break(line: str) -> bool:
    """Recognize a thematic break without promoting four-space paragraph content."""
    return (
        re.fullmatch(r" {0,3}(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})", line)
        is not None
    )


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


def read_policy_source(text: str, *, anchor_view: bool = False) -> list[PolicySourceRow]:
    """Classify policy block and inline state without inferring marks from prose.

    Section checks retain their diagnostic and paragraph-normalization input.
    Required anchors use physical margins and live text around closed comments.
    """
    lines = markdown_lines(text.removeprefix("\ufeff") if anchor_view else text)
    frontmatter_end = leading_policy_frontmatter_end(lines)
    # The anchor view and the supplemental scan each consume their own BOM.
    physical = markdown_lines(text) if anchor_view and text.startswith("\ufeff") else lines
    allow_ordered = markdown_ordered_fence_guard(physical, markdown_document=True)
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
    span_ends = policy_code_span_ends(lines, footnotes)
    inline_closers, list_comment_closers = (
        policy_inline_comment_closers(lines) if anchor_view else ([], [])
    )
    backtick_run = re.compile(r"`+")
    result: list[PolicySourceRow] = []

    def emit(
        row: int,
        value: str | None = None,
        *,
        mark: Literal["unsupported", "ambiguous_html"] | None = None,
        boundary: Literal["atx", "frontmatter"] | None = None,
    ) -> None:
        result.append(PolicySourceRow(row + 1, lines[row], value, mark, boundary))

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
            emit(row, boundary="frontmatter")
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
                emit(row, POLICY_HTML_AMBIGUITY_PREFIX + line, mark="ambiguous_html")
            if active_html_end.search(line):
                active_html_end = None
            emit(row)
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
                emit(row)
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
                emit(row, POLICY_HTML_AMBIGUITY_PREFIX + line, mark="ambiguous_html")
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
                    emit(row, POLICY_HTML_AMBIGUITY_PREFIX + line, mark="ambiguous_html")
                html_end = policy_html_block_end(
                    comment_leaf,
                    paragraph_can_continue=continuing and comment_quote_margin != offset,
                )
                if html_end is not None:
                    if html_end is POLICY_HTML_LITERAL_END and POLICY_HTML_TEXTAREA_END.search(
                        comment_leaf
                    ):
                        emit(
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
                            emit(
                                row,
                                "[unsupported comment tail] " + line,
                                mark="unsupported",
                            )
                            continue
                    emit(row)
                    continue
                active_fence = parse_markdown_fence_open(comment_leaf, MARKDOWN_FENCE_CONTEXT)
                if active_fence is not None:
                    fence_outer_margin = offset
                    comment_quote_margin = None
                    comment_reference_only = False
                    paragraph_can_continue = False
                    if "-->" in line:
                        comment_kind = None
                    emit(row)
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
                emit(row, POLICY_HTML_AMBIGUITY_PREFIX + line, mark="ambiguous_html")
            html_end = policy_html_block_end(
                line,
                paragraph_can_continue=not policy_inline_block_boundary(previous, before_previous),
            )
            if html_end is not None:
                if html_end is POLICY_HTML_LITERAL_END and POLICY_HTML_TEXTAREA_END.search(line):
                    emit(row, POLICY_HTML_AMBIGUITY_PREFIX + line, mark="ambiguous_html")
                active_html_end = None if html_end.search(line) else html_end
                html_outer_margin = 0
                close = line.find("-->")
                if close >= 0:
                    comment_kind = None
                    if line[close + 3 :].strip(" \t"):
                        emit(
                            row,
                            "[unsupported comment tail] " + line,
                            mark="unsupported",
                        )
                        continue
                emit(row)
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
                emit(row)
                continue
        if comment_kind is None and code_end is None:
            if row in footnotes:
                if (outer := footnote_outer.get(row)) is not None:
                    list_content_indent = outer[0][1] if outer and outer[0][0] == "list" else None
                emit(row)
                paragraph_can_continue = False
                quoted_paragraph_can_continue = False
                continue
            if POLICY_HTML_AMBIGUOUS_START.match(line):
                # These starts differ between CommonMark 0.31.2 and GFM 0.29.
                # Keep document-level uncertainty visible even outside a section.
                emit(row, POLICY_HTML_AMBIGUITY_PREFIX + line, mark="ambiguous_html")
            if row in footnote_prose:
                emit(row, "[unsupported indented policy] " + line, mark="unsupported")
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
                emit(row, "[unsupported quoted policy] " + line, mark="unsupported")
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
                emit(
                    row,
                    "[unsupported ordered continuation] " + line,
                    mark="unsupported",
                )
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
                    emit(row, "[unsupported nested policy] " + line, mark="unsupported")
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
                emit(row, "[unsupported quoted policy] " + line, mark="unsupported")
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
                    emit(row, "[unsupported list code] " + line, mark="unsupported")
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
                emit(row)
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
                    emit(row, "[unsupported quoted policy] " + line, mark="unsupported")
                else:
                    emit(row)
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
                    emit(row, "[unsupported quoted policy] " + line, mark="unsupported")
                    continue
                else:
                    emit(row)
                    continue
            if re.match(r"^(?: {4}| *\t)", line):
                if paragraph_can_continue:
                    emit(row, "[unsupported indented policy] " + line, mark="unsupported")
                else:
                    emit(row)
                continue
            if html_end is not None:
                # A block start wins over inline delimiters on this whole line.
                if html_end is POLICY_HTML_LITERAL_END and POLICY_HTML_TEXTAREA_END.search(line):
                    emit(row, POLICY_HTML_AMBIGUITY_PREFIX + line, mark="ambiguous_html")
                active_html_end = None if html_end.search(line) else html_end
                html_outer_margin = 0
                paragraph_can_continue = False
                quoted_paragraph_can_continue = False
                list_content_indent = None
                emit(row)
                continue
        # Keep an ATX block break even when its own inline text is unsupported.
        # A heading-like line in an open comment or code span is still content.
        boundary: Literal["atx"] | None = (
            "atx" if comment_kind is None and code_end is None and is_policy_heading(line) else None
        )
        visible: list[str] = []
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
            emit(row, observed, mark="unsupported", boundary=boundary)
        else:
            emit(row, live_source if anchor_view else observed, boundary=boundary)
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
    return result


def operative_markdown_lines(text: str) -> list[str]:
    """Return section rows from the reader shared by headings and structural phrases."""
    return [row.value or "" for row in read_policy_source(text)]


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


def fill_plain_phrase_run(
    run: list[PolicySourceRow], output: list[str], *, fold_wrapping: bool
) -> None:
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
    if fold_wrapping:
        start = 0
        for index, value in enumerate([*accepted, ""]):
            if not value:
                if start < index:
                    output[run[start].line_number - 1] = normalize_policy_paragraph(
                        "\n".join(accepted[start:index])
                    )
                start = index + 1
        return
    for row, value in zip(run, accepted, strict=True):
        output[row.line_number - 1] = value


def required_anchor_inputs(text: str, *, fold_phrase_wrapping: bool = False) -> tuple[str, str]:
    """Build distinct heading and structural phrase views from trusted live rows."""
    rows = read_policy_source(text, anchor_view=True)
    if not rows or any(row.mark == "ambiguous_html" for row in rows):
        return "", ""
    headings = [""] * rows[-1].line_number
    phrases = [""] * rows[-1].line_number
    run: list[PolicySourceRow] = []
    for row in rows:
        index = row.line_number - 1
        # Removing an inline comment can leave only its indentation.
        eligible = row.mark is None and bool(row.value and row.value.strip(" \t"))
        if eligible:
            headings[index] = row.source
        if row.boundary is not None or not row.source.strip(" \t"):
            fill_plain_phrase_run(run, phrases, fold_wrapping=fold_phrase_wrapping)
            run.clear()
            if row.boundary == "atx" and eligible and row.value is not None:
                phrase = plain_phrase_heading(row.value)
                phrases[index] = (
                    normalize_policy_paragraph(phrase) if fold_phrase_wrapping else phrase
                )
        else:
            run.append(row)
    fill_plain_phrase_run(run, phrases, fold_wrapping=fold_phrase_wrapping)
    return "\n".join(headings), "\n".join(phrases)


def claude_container_content(line: str) -> tuple[str, str]:
    """Return a line with Markdown container prefixes blanked and its content."""
    offset = 0
    steps = 0
    while offset < len(line) and steps < MAXIMUM_CLAUDE_CONTAINER_STEPS:
        advanced = False
        _depth, quote_offset = consume_blockquote_prefix(line[offset:])
        if quote_offset:
            offset += quote_offset
            steps += 1
            advanced = True
            if steps == MAXIMUM_CLAUDE_CONTAINER_STEPS:
                break
        list_match = LIST_MARKER_RE.match(line[offset:])
        if list_match is not None:
            offset += list_match.start("rest")
            steps += 1
            advanced = True
        if not advanced:
            break
    return " " * offset + line[offset:], line[offset:]


def claude_import_lines(text: str) -> list[ClaudeImportLine]:
    """Return visible lines with literals blanked and paragraph identities assigned."""
    lines: list[ClaudeImportLine] = []
    in_block_comment = False
    active_fence: MarkdownFence | None = None
    for line in markdown_lines(text):
        normalized, content = claude_container_content(line)
        if in_block_comment:
            comment_end = content.find("-->")
            if comment_end == -1:
                lines.append(ClaudeImportLine(source="", visible=""))
                continue
            in_block_comment = False
            tail_start = len(line) - len(content) + comment_end + 3
            visible = " " * tail_start + line[tail_start:]
            lines.append(ClaudeImportLine(source=visible, visible=visible))
            continue
        if active_fence is not None:
            fence_content = active_fence_content(line, active_fence)
            if fence_content is not None:
                if parse_fence_close_from_content(
                    fence_content,
                    fence_character=active_fence.character,
                    minimum_length=active_fence.length,
                    allow_arbitrary_indent=active_fence.allow_arbitrary_indent,
                ):
                    active_fence = None
                lines.append(ClaudeImportLine(source="", visible=""))
                continue
            active_fence = None
        comment_start = re.match(r"^ {0,3}<!--", content)
        if comment_start is not None:
            comment_end = content.find("-->", comment_start.end())
            if comment_end == -1:
                in_block_comment = True
                lines.append(ClaudeImportLine(source="", visible=""))
                continue
            tail_start = len(line) - len(content) + comment_end + 3
            visible = " " * tail_start + line[tail_start:]
            lines.append(ClaudeImportLine(source=visible, visible=visible))
            continue
        active_fence = parse_markdown_fence_open(line, MARKDOWN_FENCE_CONTEXT)
        if active_fence is not None:
            lines.append(ClaudeImportLine(source="", visible=""))
            continue
        lines.append(ClaudeImportLine(source=line, visible=normalized))
    return classify_claude_paragraphs(lines)


def claude_paragraph_text(content: str, *, paragraph_active: bool = False) -> bool:
    """Return whether content can continue an active Markdown paragraph."""
    if not content.strip(" \t"):
        return False
    if (
        is_policy_heading(content)
        or is_policy_thematic_break(content)
        or starts_policy_list(content)
        or parse_markdown_fence_open(content, MARKDOWN_FENCE_CONTEXT) is not None
        or policy_html_block_end(content, paragraph_can_continue=paragraph_active) is not None
        or POLICY_HTML_AMBIGUOUS_START.match(content) is not None
        or re.fullmatch(r" {0,3}(?:=+|-+)[ \t]*", content) is not None
        or re.match(r"^ {0,3}\[[^\]]+\]:", content) is not None
    ):
        return False
    return paragraph_active or re.match(r"^(?: {4}| *\t)", content) is None


ClaudeContainerStep = tuple[str, int]


@dataclass(frozen=True)
class ClaudeContinuation:
    """One active paragraph continuation resolved against its container path."""

    content_offset: int
    ordered_marker_is_text: bool = False


def claude_explicit_container(
    source: str,
) -> tuple[tuple[ClaudeContainerStep, ...], int, bool]:
    """Return the ordered visible container path, content offset, and overflow."""
    steps: list[ClaudeContainerStep] = []
    offset = 0
    while len(steps) < MAXIMUM_CLAUDE_CONTAINER_STEPS:
        quote_depth, quote_offset = consume_blockquote_prefix(source[offset:])
        if quote_depth:
            steps.append(("quote", quote_depth))
            offset += quote_offset
            continue
        list_match = LIST_MARKER_RE.match(source[offset:])
        if list_match is not None and not is_policy_thematic_break(source[offset:]):
            list_indent = list_match.start("rest")
            steps.append(("list", list_indent))
            offset += list_indent
            continue
        break
    quote_depth, _quote_offset = consume_blockquote_prefix(source[offset:])
    list_match = LIST_MARKER_RE.match(source[offset:])
    overflow = len(steps) == MAXIMUM_CLAUDE_CONTAINER_STEPS and (
        quote_depth > 0
        or (list_match is not None and not is_policy_thematic_break(source[offset:]))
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
    for kind, amount in active_steps:
        if kind == "quote":
            depth, consumed = consume_blockquote_prefix(source[offset:], max_depth=amount)
            # A quote reached only after omitting its owning list indentation is
            # an ancestor quote that interrupts the old list-item paragraph.
            if consumed and omitted_list_indentation:
                return None
            offset += consumed
            omitted_container_prefix = omitted_container_prefix or depth < amount
            continue
        remaining = source[offset:]
        leading_spaces = len(remaining) - len(remaining.lstrip(" "))
        if leading_spaces >= amount:
            offset += amount
        else:
            omitted_container_prefix = True
            omitted_list_indentation = True

    # Ordered markers whose start is not 1 cannot interrupt a paragraph at the
    # deepest container that stayed open. They are still boundaries after an
    # active list indentation was omitted, where they are sibling/ancestor
    # items rather than paragraph text.
    relative_list = LIST_MARKER_RE.match(source[offset:])
    if relative_list is not None and not omitted_container_prefix:
        marker = relative_list.group("marker")
        if marker[0].isdigit() and int(marker[:-1]) != 1:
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
    for line in lines:
        source = line.source
        if not source.strip(" \t"):
            classified.append(line)
            active_paragraph_id = None
            active_steps = ()
            continue

        explicit_steps, explicit_prefix_end, overflow = claude_explicit_container(source)
        continuation = None
        if active_paragraph_id is not None and not overflow:
            continuation = claude_continuation_content_offset(
                source, active_steps, explicit_prefix_end
            )
        same_container = continuation is not None
        content_offset = continuation.content_offset if continuation else explicit_prefix_end
        content = source[content_offset:]
        can_continue = not overflow and (
            (continuation is not None and continuation.ordered_marker_is_text)
            or claude_paragraph_text(content, paragraph_active=same_container)
        )
        if same_container and can_continue:
            paragraph_id = active_paragraph_id
        else:
            paragraph_id = next_paragraph_id
            next_paragraph_id += 1
        classified.append(replace(line, paragraph_id=paragraph_id))

        if same_container and can_continue:
            active_paragraph_id = paragraph_id
        elif can_continue:
            active_paragraph_id = paragraph_id
            active_steps = explicit_steps if not overflow else ()
        else:
            active_paragraph_id = None
            active_steps = ()
    return classified


def mask_matched_claude_code_spans(lines: list[ClaudeImportLine]) -> list[str]:
    """Blank spans matched within one paragraph; leave unmatched runs live."""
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
    masked = list(flat)
    position = 0
    while position < len(flat):
        if flat[position] == "\\" and position + 1 < len(flat):
            position += 2
            continue
        if flat[position] != "`":
            position += 1
            continue
        run_end = position + 1
        while run_end < len(flat) and flat[run_end] == "`":
            run_end += 1
        span_end = absolute_ends.get(position)
        if span_end is None:
            position = run_end
            continue
        for index in range(position, span_end):
            if masked[index] != "\n":
                masked[index] = " "
        position = span_end
    return "".join(masked).split("\n")


def active_claude_imports(path: str, text: str) -> tuple[ActiveClaudeImport, ...]:
    """Return active Claude imports from one retained governed document."""
    imports: list[ActiveClaudeImport] = []
    lines = mask_matched_claude_code_spans(claude_import_lines(text))
    for line_number, line in enumerate(lines, 1):
        for match in CLAUDE_IMPORT_PATTERN.finditer(line):
            imports.append(
                ActiveClaudeImport(
                    path=path,
                    line=line_number,
                    target=match.group("target"),
                )
            )
    return tuple(imports)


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


def run_bounded_git(
    repo_root: Path,
    arguments: list[str],
    *,
    allowed_returncodes: tuple[int, ...] = (0,),
) -> bytes:
    """Run one shell-free Git query with bounded captured output."""
    try:
        process = subprocess.Popen(
            ["git", "-C", str(repo_root), *arguments],
            env=sanitized_git_environment(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except FileNotFoundError as error:
        raise InstructionContractValidationError(
            "Git is required to inspect tracked Claude local memory for this worktree."
        ) from error
    except OSError as error:
        raise InstructionContractValidationError(
            f"Git inventory could not start: {os_error_diagnostic(error)}."
        ) from error

    stdout = bytearray()
    stderr = bytearray()
    output_exceeded = threading.Event()
    reader_errors: list[OSError] = []
    reader_error_lock = threading.Lock()

    def read_stream(stream: Any, destination: bytearray) -> None:
        try:
            while True:
                chunk = stream.read(64 * 1024)
                if not chunk:
                    return
                remaining = MAXIMUM_GIT_OUTPUT_BYTES + 1 - len(destination)
                destination.extend(chunk[:remaining])
                if len(destination) > MAXIMUM_GIT_OUTPUT_BYTES:
                    output_exceeded.set()
                    try:
                        process.kill()
                    except OSError:
                        pass
                    return
        except OSError as error:
            with reader_error_lock:
                reader_errors.append(error)
        finally:
            try:
                stream.close()
            except OSError as error:
                with reader_error_lock:
                    reader_errors.append(error)

    assert process.stdout is not None
    assert process.stderr is not None
    stdout_stream = process.stdout
    stderr_stream = process.stderr
    stdout_thread = threading.Thread(target=read_stream, args=(stdout_stream, stdout), daemon=True)
    stderr_thread = threading.Thread(target=read_stream, args=(stderr_stream, stderr), daemon=True)
    stdout_thread.start()
    stderr_thread.start()
    deadline = time.monotonic() + GIT_TIMEOUT_SECONDS

    try:
        process.wait(timeout=max(0.0, deadline - time.monotonic()))
    except subprocess.TimeoutExpired as error:
        try:
            process.kill()
        except OSError:
            pass
        try:
            process.wait(timeout=max(0.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            pass
        raise InstructionContractValidationError(
            f"Git inventory timed out after {GIT_TIMEOUT_SECONDS} seconds."
        ) from error
    for thread in (stdout_thread, stderr_thread):
        thread.join(timeout=max(0.0, deadline - time.monotonic()))
    if stdout_thread.is_alive() or stderr_thread.is_alive():
        raise InstructionContractValidationError(
            f"Git inventory streams did not close within {GIT_TIMEOUT_SECONDS} seconds."
        )
    if reader_errors:
        reader_error = reader_errors[0]
        raise InstructionContractValidationError(
            f"Git inventory output could not be read: {os_error_diagnostic(reader_error)}."
        ) from reader_error
    if output_exceeded.is_set():
        raise InstructionContractValidationError(
            "Git inventory output exceeded the one-mebibyte per-stream limit."
        )
    if process.returncode not in allowed_returncodes:
        try:
            detail = bytes(stderr).decode("utf-8", errors="strict").strip()
        except UnicodeDecodeError as error:
            raise InstructionContractValidationError(
                "Git inventory failed and emitted non-UTF-8 diagnostics."
            ) from error
        if detail:
            detail = detail.splitlines()[-1][:500]
            raise InstructionContractValidationError(f"Git inventory failed: {detail}")
        raise InstructionContractValidationError(
            f"Git inventory failed with exit code {process.returncode}."
        )
    return bytes(stdout)


def decode_git_output(output: bytes, purpose: str) -> str:
    """Decode trusted-size Git output or fail closed on malformed bytes."""
    try:
        return output.decode("utf-8", errors="strict")
    except UnicodeDecodeError as error:
        raise InstructionContractValidationError(
            f"Git {purpose} output is not valid UTF-8."
        ) from error


def git_inventory_safe_prefix(repo_root: Path) -> list[str]:
    """Prevent repository-configured fsmonitor callbacks before reading the index."""
    version_text = decode_git_output(run_bounded_git(repo_root, ["--version"]), "version")
    match = re.match(r"^git version ([0-9]+)\.([0-9]+)", version_text.strip())
    if match is not None and tuple(map(int, match.groups())) >= (2, 36):
        return ["-c", "core.fsmonitor=false"]
    # Git <=2.35.1 treats even 'false' as a hook pathname, not a Boolean.
    # NUL termination distinguishes a configured empty value from an absent key.
    configured = run_bounded_git(
        repo_root,
        ["config", "-z", "--get-all", "core.fsmonitor"],
        allowed_returncodes=(0, 1),
    )
    if configured:
        raise InstructionContractValidationError(
            "Safe Git inventory requires Git detected as >=2.36 or an unconfigured "
            "core.fsmonitor setting for the validation root."
        )
    return []


def tracked_claude_local_memory(
    repo_root: Path,
) -> tuple[tuple[TrackedClaudeLocalMemory, ...], bool]:
    """Return matching Git-index paths and whether this root has its own worktree."""
    git_marker = repo_root / ".git"
    try:
        marker_status = git_marker.lstat()
    except FileNotFoundError:
        return (), False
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


def parse_policy_body(
    lines: list[str],
    *,
    blocks: list[PolicyBlock] | None = None,
    hard_breaks: list[str] | None = None,
) -> tuple[list[str], list[RequiredTable]]:
    """Parse full paragraph/list-item clauses and strict, unescaped pipe tables.

    Inline pipes and multiline table cells are outside this policy subset.
    Malformed tables raise rather than quietly dropping decision rows.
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
            cells: list[tuple[str, ...]] = []
            while index < len(lines) and lines[index].startswith("|"):
                row = lines[index]
                if not row.endswith("|") or "\\|" in row:
                    raise InstructionContractValidationError("Malformed policy table row.")
                row_cells = tuple(cell.strip(" \t") for cell in row[1:-1].split("|"))
                if any(POLICY_CELL_PATTERN.fullmatch(cell) is None for cell in row_cells):
                    raise InstructionContractValidationError("Noncanonical observed policy cell.")
                cells.append(row_cells)
                index += 1
            if (
                len(cells) < 3
                or len(cells[0]) < 2
                or any(len(row) != len(cells[0]) for row in cells)
                or any(not re.fullmatch(r":?-{3,}:?", cell) for cell in cells[1])
                or any(not cell for row in (cells[0], *cells[2:]) for cell in row)
                or len({row[0] for row in cells[2:]}) != len(cells[2:])
            ):
                raise InstructionContractValidationError("Malformed or duplicate policy table.")
            table = RequiredTable(cells[0], tuple(cells[2:]))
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
) -> list[str]:
    """Return stable, individually waivable failures for scoped policy contracts."""
    failures: list[str] = []
    lines = operative_markdown_lines(text)
    ambiguous_html = [line for line in lines if line.startswith(POLICY_HTML_AMBIGUITY_PREFIX)]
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
        hard_breaks: list[str] = []
        paragraphs, _ = parse_policy_body(
            ["" if line.startswith("|") else line for line in body],
            hard_breaks=hard_breaks,
        )
        if hard_breaks:
            identity = policy_inventory_digest(
                serialized_policy_blocks(expected_blocks), hard_breaks
            )
            failures.append(f"{prefix}:hard-break:{identity}")
        malformed = False
        observed_blocks: list[PolicyBlock] = []
        observed_tables: object
        try:
            _, tables = parse_policy_body(body, blocks=observed_blocks)
        except InstructionContractValidationError:
            malformed = True
            tables = []
            observed_tables = {
                "malformed": [line for line in body if line.startswith("|")],
                "body": body,
            }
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
        if section.required_paragraphs and section.required_tables and not malformed:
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


def markdown_html_token_ends(text: str) -> dict[int, int]:
    """Index raw HTML tokens without reparsing shared malformed tag suffixes.

    This lexical index does not remove source. The inline scanner consults it
    only outside accepted Markdown components and matched code spans.
    """
    positions = {
        token: [match.start() for match in re.finditer(re.escape(token), text)]
        for token in ('"', "'", ">", "-->", "?>", "]]>")
    }
    tails: dict[int, int] = {}
    space = re.compile(r"[ \t\n\f\r]+")
    attribute = re.compile(r"[A-Za-z_:][A-Za-z0-9_.:-]*")
    unquoted = re.compile(r"[^ \t\n\f\r\"'=<>`]+")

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
    for opening in re.finditer("<", text):
        start = opening.start()
        end = -1
        if text.startswith("<!--", start):
            if text.startswith("<!-->", start):
                end = start + 5
            elif text.startswith("<!--->", start):
                end = start + 6
            else:
                end = following("-->", start + 4)
        elif text.startswith("<?", start):
            end = following("?>", start + 2)
        elif text.startswith("<![CDATA[", start):
            end = following("]]>", start + 9)
        elif re.match(r"<![A-Za-z]", text[start : start + 3]):
            end = following(">", start + 3)
        else:
            name = tag.match(text, start)
            if name is not None:
                if text.startswith("</", start):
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


def markdown_indented_code_lines(
    text: str,
    definition_ends: dict[int, int] | None = None,
    *,
    include_indented: bool = True,
    active_definitions: set[int] | None = None,
    content_columns: dict[int, int] | None = None,
    footnote_block_rows: dict[int, bool] | None = None,
    allow_ordered: Callable[[int], bool] | None = None,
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
    physical = markdown_lines(text)
    if allow_ordered is None:
        allow_ordered = markdown_ordered_fence_guard(physical, markdown_document=True)
    outside_openers: dict[int, tuple[support.FenceContainer, ...]] = {}
    footnote_prose: dict[int, support.FootnoteProse] = {}
    footnotes = footnote_fence_rows(
        physical,
        markdown_document=True,
        outer_opening_containers=outside_openers,
        post_fence_prose=footnote_prose,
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
        if active_fence is not None:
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
        opened_fence = parse_markdown_fence_open(
            line, MARKDOWN_FENCE_CONTEXT, row=row, allow_ordered=allow_ordered
        )
        offset = 0
        matched = 0
        space_end = 0
        for kind, margin in containers:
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
        if active_html_end is not None:
            if matched == len(containers):
                code_lines.add(line_number)
                if active_html_end.search(content):
                    active_html_end = None
                paragraph_active = False
                continue
            active_html_end = None
        html_end = markdown_link_html_block_end(content, paragraph_active=paragraph_active)
        heading = is_policy_heading(content)
        setext = (
            paragraph_active
            and matched == len(containers)
            and re.fullmatch(r" {0,3}(?:=+|-+)[ ]*", content) is not None
        )
        separator = is_policy_thematic_break(content) or (
            re.fullmatch(r" {0,3}(?:=+|-+)[ ]*", content) is not None
        )
        starts_container = markdown_link_container(
            line,
            offset,
            paragraph_active=paragraph_active and matched == len(containers),
        )
        if (
            paragraph_active
            and not blank
            and not heading
            and not separator
            and starts_container is None
            and opened_fence is None
            and html_end is None
        ):
            # Indentation alone cannot interrupt an open paragraph, including
            # lazy continuations that omit a quote or list prefix.
            continue
        del containers[matched:]
        while quote_positions and quote_positions[-1] >= matched:
            quote_positions.pop()
        paragraph_active = False
        if blank or setext:
            continue
        thematic_start, thematic_end = markdown_thematic_suffix(line)
        while not (
            thematic_start <= offset <= thematic_end
            and markdown_prefix_end(line, offset) - offset <= 3
        ):
            container = markdown_link_container(line, offset)
            if container is None:
                break
            kind, end = container
            if kind == "quote":
                quote_positions.append(len(containers))
            if kind == "list" and markdown_prefix_end(line, end) >= len(line):
                empty_list = len(containers)
            containers.append((kind, end - offset))
            offset = end
        if content_columns is not None:
            content_columns[line_number] = offset
        content = line[offset:]
        if markdown_prefix_end(line, offset) - offset >= 4:
            if include_indented:
                code_lines.add(line_number)
            continue
        if definition_ends is not None and line_number in definition_ends:
            definition_end = definition_ends[line_number]
            if active_definitions is not None:
                active_definitions.add(line_number)
            continue
        html_end = markdown_link_html_block_end(content, paragraph_active=False)
        if html_end is not None:
            code_lines.add(line_number)
            if not html_end.search(content):
                active_html_end = html_end
            continue
        active_fence = opened_fence
        if active_fence is not None:
            code_lines.add(line_number)
        paragraph_active = bool(content.strip(" ")) and not (
            active_fence is not None
            or is_policy_heading(content)
            or is_policy_thematic_break(content)
            or re.fullmatch(r" {0,3}(?:=+|-+)[ ]*", content) is not None
        )
    return code_lines


def markdown_reference_definition_ends(
    spans: list[list[tuple[int, str]]],
) -> dict[int, int]:
    """Index complete definition boundaries with the existing component grammar."""
    ends: dict[int, int] = {}
    for span in spans:
        text = "\n".join(line for _, line in span)
        starts: list[int] = []
        offset = 0
        for _, line in span:
            starts.append(offset)
            offset += len(line) + 1
        labels, _closes = markdown_delimiter_pairs(text)
        definitions = {
            opening for opening, closing in labels if text[closing + 1 : closing + 2] == ":"
        }
        if not definitions:
            continue
        whitespace = [
            index
            for index, character in enumerate(text)
            if ord(character) <= 32 or ord(character) == 127
        ]
        whitespace.append(len(text))
        for opening, end, _target_start, _target_end in markdown_link_candidates(
            text, starts, whitespace
        ):
            if opening in definitions:
                first = bisect_right(starts, opening) - 1
                last = bisect_right(starts, end - 1) - 1
                ends[span[first][0]] = span[last][0]
    return ends


def markdown_link_spans(
    text: str,
    fence_context: str,
    reference_labels: set[str] | None = None,
    definition_lines: set[int] | None = None,
) -> list[list[tuple[int, str]]]:
    """Locate contextual definitions while removing literal blocks from link spans."""
    if fence_context != MARKDOWN_FENCE_CONTEXT:
        spans = markdown_live_link_spans(text, fence_context, set())
        active_definitions = set(markdown_reference_definition_ends(spans))
        if reference_labels is not None:
            reference_labels.update(markdown_definition_labels(spans, active_definitions))
        if definition_lines is not None:
            definition_lines.update(active_definitions)
        return spans
    content_columns: dict[int, int] = {}
    footnote_blocks: dict[int, bool] = {}
    allow_ordered = markdown_ordered_fence_guard(markdown_lines(text), markdown_document=True)
    literal_lines = markdown_indented_code_lines(
        text,
        include_indented=False,
        content_columns=content_columns,
        footnote_block_rows=footnote_blocks,
        allow_ordered=allow_ordered,
    )
    spans = markdown_live_link_spans(
        text,
        fence_context,
        literal_lines,
        content_columns=content_columns,
        footnote_block_rows=footnote_blocks,
    )
    definition_ends = markdown_reference_definition_ends(spans)
    active_definitions = set()
    code_lines = markdown_indented_code_lines(
        text,
        definition_ends,
        active_definitions=active_definitions,
        content_columns=content_columns,
        allow_ordered=allow_ordered,
    )
    if reference_labels is not None:
        reference_labels.update(markdown_definition_labels(spans, active_definitions))
    if definition_lines is not None:
        definition_lines.update(active_definitions)
    return markdown_live_link_spans(
        text,
        fence_context,
        code_lines,
        content_columns=content_columns,
        footnote_block_rows=footnote_blocks,
    )


def markdown_live_link_spans(
    text: str,
    fence_context: str,
    code_lines: set[int],
    *,
    content_columns: dict[int, int] | None = None,
    footnote_block_rows: dict[int, bool] | None = None,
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
        list_match = LIST_MARKER_RE.match(content)
        footnote_block = footnote_block_rows is not None and line_number in footnote_block_rows
        heading = re.match(r"^ {0,3}#{1,6}(?:[ \t]|$)", content) is not None or (
            footnote_block_rows is not None and footnote_block_rows.get(line_number, False)
        )
        separator = re.fullmatch(r" {0,3}(?:[-*_][ \t]*){3,}| {0,3}=+[ \t]*", content) is not None
        # A plain unprefixed line can lazily continue a quote/list paragraph.
        new_container = depth != quote_depth and depth != 0
        if current and (
            line_number != previous_line + 1
            or new_container
            or list_match
            or footnote_block
            or heading
            or separator
        ):
            spans.append(current)
            current = []
        if not content.strip(" \t"):
            if current:
                spans.append(current)
                current = []
            quote_depth = 0
        else:
            if content_columns is not None:
                content = markdown_source_content(line, content_columns.get(line_number, 0))
            elif list_match:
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


def markdown_delimiter_pairs(text: str) -> tuple[list[tuple[int, int]], dict[int, int]]:
    """Index bracket candidates and balanced parentheses in one bounded pass."""
    brackets: list[int] = []
    parentheses: list[int] = []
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
        elif character == ")" and parentheses:
            closes[parentheses.pop()] = index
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
    text: str, index: int, closes: dict[int, int], whitespace: list[int]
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
            if closing is None or closing >= next_space:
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


def markdown_link_component(
    text: str,
    opening: int,
    closing: int,
    closes: dict[int, int],
    whitespace: list[int],
    line_start: int,
) -> tuple[int, int, int] | None:
    """Return consumed end and raw target indices for a complete link component."""
    component = closing + 1
    if component >= len(text) or text[component] not in "(:":
        return None
    is_reference = text[component] == ":"
    if is_reference and (
        opening - line_start > 3 or text[line_start:opening] not in ("", " ", "  ", "   ")
    ):
        return None
    index = markdown_link_space(text, component + 1)
    if index < 0:
        return None
    destination = markdown_link_destination(text, index, closes, whitespace)
    if destination is None:
        return None
    end, target_start, target_end = destination
    after_space = markdown_link_space(text, end)
    if after_space < 0:
        return None
    if not is_reference and after_space < len(text) and text[after_space] == ")":
        return after_space + 1, target_start, target_end
    title_end = markdown_link_title_end(text, after_space) if after_space > end else -1
    if is_reference:
        line_end = text.find("\n", end)
        line_end = len(text) if line_end < 0 else line_end
        if title_end >= 0:
            suffix_end = text.find("\n", title_end)
            suffix_end = len(text) if suffix_end < 0 else suffix_end
            if text[title_end:suffix_end].strip(" \t"):
                title_end = -1
        if title_end >= 0 or not text[end:line_end].strip(" \t"):
            return title_end if title_end >= 0 else end, target_start, target_end
    elif title_end >= 0:
        final = markdown_link_space(text, title_end)
        if final >= 0 and final < len(text) and text[final] == ")":
            return final + 1, target_start, target_end
    return None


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
    whitespace: list[int],
    reference_labels: set[str] | None = None,
    definition_starts: set[int] | None = None,
) -> list[tuple[int, int, int, int]]:
    """Scan inline labels while keeping destinations and definitions literal.

    Each accepted candidate records its opening, consumed end and raw target
    bounds. Raw parentheses retain their destination grammar. Code spans only
    control brackets in inline text, never backticks inside accepted components.
    """
    raw_labels, closes = markdown_delimiter_pairs(text)
    definitions = {
        opening: closing
        for opening, closing in raw_labels
        if text[closing + 1 : closing + 2] == ":"
    }
    code_ends = markdown_code_span_ends(text)
    html_ends = markdown_html_token_ends(text)
    bracket_closes = dict(raw_labels)
    # Each frame records its candidate and visible-link checkpoints. Successful
    # images contain label links; no child needs to rescan all ancestor frames.
    brackets: list[tuple[int, int, int, bool]] = []
    candidates: list[tuple[int, int, int, int]] = []
    visible_links = 0
    reference_labels = reference_labels or set()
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
        if character == "<" and index in html_ends:
            index = html_ends[index]
            continue
        opening = index
        closing = definitions.get(index) if character == "[" else None
        if closing is not None:
            line_start = starts[bisect_right(starts, opening) - 1]
            # Paragraph lookalikes stay inline; their apparent titles can
            # contain real links that definition consumption would hide.
            if definition_starts is None or line_start in definition_starts:
                component = markdown_link_component(
                    text, opening, closing, closes, whitespace, line_start
                )
                if component is not None:
                    end, target_start, target_end = component
                    candidates.append((opening, end, target_start, target_end))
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
                line_start = starts[bisect_right(starts, opening) - 1]
                component = markdown_link_component(
                    text, opening, index, closes, whitespace, line_start
                )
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


def markdown_span_link_targets(
    span: list[tuple[int, str]],
    reference_labels: set[str] | None = None,
    definition_lines: set[int] | None = None,
) -> list[tuple[int, str]]:
    """Extract the supported link surface from one contiguous live text span."""
    text = "\n".join(line for _, line in span)
    starts: list[int] = []
    offset = 0
    for _, line in span:
        starts.append(offset)
        offset += len(line) + 1
    whitespace = [
        index
        for index, character in enumerate(text)
        if ord(character) <= 32 or ord(character) == 127
    ]
    whitespace.append(len(text))
    definition_starts = (
        None
        if definition_lines is None
        else {start for start, (line, _) in zip(starts, span) if line in definition_lines}
    )
    targets: list[tuple[int, str]] = []
    consumed_until = 0
    for opening, end, target_start, target_end in sorted(
        markdown_link_candidates(text, starts, whitespace, reference_labels, definition_starts)
    ):
        if opening < consumed_until:
            continue
        if markdown_link_opening_is_image(text, opening):
            continue
        line_index = bisect_right(starts, opening) - 1
        targets.append((span[line_index][0], text[target_start:target_end]))
        consumed_until = end
    return targets


def markdown_link_targets_from_text(
    text: str, *, fence_context: str = MARKDOWN_FENCE_CONTEXT
) -> tuple[tuple[int, str], ...]:
    """Extract bounded multiline links, not a general CommonMark rendering tree."""
    reference_labels: set[str] = set()
    definition_lines: set[int] = set()
    spans = markdown_link_spans(text, fence_context, reference_labels, definition_lines)
    return tuple(
        target
        for span in spans
        for target in markdown_span_link_targets(span, reference_labels, definition_lines)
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
        text = read_repository_text(path, repo_root, maximum_bytes=MAXIMUM_INPUT_BYTES)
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
    matches: list[tuple[int, str]] = []
    if obligation.reference_kind == "markdown-relative-link":
        for line_number, target in markdown_link_targets_from_text(text):
            if resolve_relative_markdown_target(obligation.path, target) == obligation.target_path:
                matches.append((line_number, target))
    else:
        for line_number, line in lines_outside_markdown_fences(
            text, fence_context=MARKDOWN_FENCE_CONTEXT, markdown_document=True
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
) -> InstructionContractReport:
    """Validate selected instruction contracts against the working tree."""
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
    tracked_local_memory, tracked_inventory_applicable = tracked_claude_local_memory(repo_root)
    if not tracked_inventory_applicable:
        warnings = (
            *warnings,
            "Tracked Claude local memory: N/A; the validation root has no .git marker.",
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

        text = read_instruction_file(repo_root, contract.path)
        if text is None:
            authorized_removal = authorized_removal_for(protected_decisions, contract.path)
            if authorized_removal is not None:
                authorized_removals.append(authorized_removal)
            else:
                missing_files.append(MissingFile(path=contract.path))
            continue

        checked_contracts.append(contract)
        if contract.path.rsplit("/", 1)[-1] == "CLAUDE.md":
            active_imports.extend(active_claude_imports(contract.path, text))
        heading_text = phrase_text = ""
        if contract.required_headings or contract.required_phrases:
            # Existing table-shape contracts allow wrapping within a live phrase paragraph.
            if any(
                section.required_table_columns and section_applies(section, included_modules)
                for section in contract.required_sections
            ):
                heading_text, phrase_text = required_anchor_inputs(text, fold_phrase_wrapping=True)
            else:
                heading_text, phrase_text = required_anchor_inputs(text)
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
            if phrase in phrase_text:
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

        for anchor in section_failures(text, contract.required_sections, included_modules):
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

            text = read_instruction_file(repo_root, obligation.path)
            if text is None:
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

            scannable_text = strip_fenced_code_blocks(text)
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
            if read_instruction_file(repo_root, reference_obligation.path) is None:
                removal = authorized_removal_for(protected_decisions, reference_obligation.path)
                if removal is not None:
                    if removal.path not in authorized_removal_paths:
                        authorized_removals.append(removal)
                        authorized_removal_paths.add(removal.path)
                elif reference_obligation.path not in missing_file_paths:
                    missing_files.append(MissingFile(path=reference_obligation.path))
                    missing_file_paths.add(reference_obligation.path)
                continue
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
        warnings=warnings,
        active_claude_imports=tuple(active_imports),
        tracked_claude_local_memory=tracked_local_memory,
        tracked_claude_local_memory_inventory_applicable=tracked_inventory_applicable,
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
            print(
                "  A required phrase counts only in a plain paragraph or heading line that "
                "starts at the left margin, is outside lists, block quotes, tables, and code, "
                "and holds no <, [, ], or | character."
            )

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


def fail(message: str) -> NoReturn:
    """Print an error and exit non-zero."""
    print(f"ERROR: {message}", file=sys.stderr)
    raise SystemExit(1)


def file_digest(root: Path, path: str) -> str:
    """Bind a declaration to exact normalized UTF-8 content or an absent file."""
    text = read_instruction_file(root, path)
    return "absent" if text is None else hashlib.sha256(text.encode("utf-8")).hexdigest()
