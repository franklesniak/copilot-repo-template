"""Validate a downstream repository's retained template adoption state."""

# ruff: noqa: E402

from __future__ import annotations

import argparse
import posixpath
import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import NoReturn
from urllib.parse import SplitResult, unquote

_SHARED_SCRIPTS = Path(__file__).resolve().parents[2] / ".github" / "scripts"
if str(_SHARED_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SHARED_SCRIPTS))

import instruction_contract_core
import instruction_contract_support
import validate_instruction_contracts
import validate_marker
from selected_link_inventory import git_path_spelling, selected_git_paths
from template_sync_materialization_helpers import (
    INLINE_BLOCK_ANY_MODULES,
    InlineBlockError,
    ManifestMapping,
    PathRelation,
    collect_live_inline_block_spans,
    directory_prefix_relation,
    has_file_extension,
    inline_block_module_requirement,
    is_protected_instruction_path,
    manifest_covers_directory,
)

DEFAULT_CONTRACTS_PATH = validate_instruction_contracts.DEFAULT_CONTRACTS_PATH
DEFAULT_CONTRACTS_SCHEMA_PATH = validate_instruction_contracts.DEFAULT_CONTRACTS_SCHEMA_PATH
MARKDOWN_FILE_SUFFIXES = frozenset({".md", ".mdc"})
GITHUB_INSTRUCTION_DIRECTORY = ".github/instructions"
INSTRUCTION_CATALOG_PATHS = (
    ".github/instruction-contracts.yml",
    ".template-sync/instruction-contracts.yml",
)
REQUIRED_TEMPLATE_SYNC_SUPPORT_FILES = (
    ".template-sync/scripts/validate_marker.py",
    ".template-sync/scripts/validate_instruction_contracts.py",
    ".template-sync/scripts/validate_downstream_adoption.py",
)
REQUIRED_TEMPLATE_SYNC_SCHEMA_FILES = (
    "schemas/template-sync-manifest.schema.json",
    "schemas/template-sync-marker.schema.json",
    "schemas/template-sync-instruction-contracts.schema.json",
)


class DownstreamAdoptionValidationError(Exception):
    """Raised when downstream adoption validation cannot continue."""


@dataclass(frozen=True)
class ValidationCommand:
    """A composed validator or in-process check considered by this helper."""

    name: str
    command: str


@dataclass(frozen=True)
class InstructionCatalogComparison:
    """Separate inactive parity from equal bytes or active comparison failures."""

    applicable: bool
    failures: tuple[str, ...]


@dataclass(frozen=True)
class InlineBlockFailure:
    """A template-sync inline block inconsistency in a retained file."""

    path: str
    line_number: int
    message: str


@dataclass(frozen=True)
class MarkdownLinkFailure:
    """A retained source read failure, excluded link, or missing protected target."""

    path: str
    line_number: int
    target: str
    target_path: str
    relation: validate_marker.PathRelation | None
    source_read_error: str | None = None
    missing_target: bool = False

    @property
    def inventory_target(self) -> str:
        """Use a descendant-only lookup for an unmapped instruction directory."""
        return self.target_path + "/" if self.relation is None else self.target_path


ProtectedGuideReferenceFinding = instruction_contract_core.ProtectedGuideReferenceFinding


@dataclass(frozen=True)
class DownstreamAdoptionReport:
    """Aggregate downstream adoption validation result."""

    retained_modules: tuple[str, ...]
    excluded_modules: tuple[str, ...]
    failures: tuple[str, ...]
    warnings: tuple[str, ...]
    waivers: tuple[str, ...]
    deferred_items: tuple[str, ...]
    protected_decisions: tuple[str, ...]
    commands_considered: tuple[ValidationCommand, ...]
    rendered_phrase_explanation_after: int | None = None

    @property
    def has_failures(self) -> bool:
        """Return whether any composed validation check failed."""
        return bool(self.failures)

    @property
    def has_waivers(self) -> bool:
        """Return whether the report includes visible waiver-like skips."""
        return bool(self.waivers)


def parse_args(argv: list[str]) -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(
        description=(
            "Validate downstream partial template adoption using "
            ".template-sync/marker.yml as the source of truth."
        ),
    )
    parser.add_argument(
        "--repo-root",
        default=None,
        help=(
            "Repository root to validate. Defaults to the parent of the .template-sync "
            "directory that contains this script."
        ),
    )
    parser.add_argument(
        "--marker",
        default=validate_marker.DEFAULT_MARKER_PATH,
        help=(
            "Marker path relative to the repository root. "
            f"Default: {validate_marker.DEFAULT_MARKER_PATH}"
        ),
    )
    parser.add_argument(
        "--manifest",
        default=validate_marker.DEFAULT_MANIFEST_PATH,
        help=(
            "Manifest path relative to the repository root. "
            f"Default: {validate_marker.DEFAULT_MANIFEST_PATH}"
        ),
    )
    parser.add_argument(
        "--marker-schema",
        default=validate_marker.DEFAULT_MARKER_SCHEMA_PATH,
        help=(
            "Marker JSON Schema path relative to the repository root. "
            f"Default: {validate_marker.DEFAULT_MARKER_SCHEMA_PATH}"
        ),
    )
    parser.add_argument(
        "--manifest-schema",
        default=validate_marker.DEFAULT_MANIFEST_SCHEMA_PATH,
        help=(
            "Manifest JSON Schema path relative to the repository root. "
            f"Default: {validate_marker.DEFAULT_MANIFEST_SCHEMA_PATH}"
        ),
    )
    parser.add_argument(
        "--contracts",
        default=DEFAULT_CONTRACTS_PATH,
        help=(
            "Instruction contract path relative to the repository root. "
            f"Default: {DEFAULT_CONTRACTS_PATH}"
        ),
    )
    parser.add_argument(
        "--contracts-schema",
        default=DEFAULT_CONTRACTS_SCHEMA_PATH,
        help=(
            "Instruction contract JSON Schema path relative to the repository root. "
            f"Default: {DEFAULT_CONTRACTS_SCHEMA_PATH}"
        ),
    )
    parser.add_argument(
        "--require-marker",
        action="store_true",
        help="Fail when the marker file is absent instead of treating the run as a no-op.",
    )
    return parser.parse_args(argv)


def validation_commands(require_marker: bool) -> tuple[ValidationCommand, ...]:
    """Return composed command surfaces considered by this helper."""
    marker_suffix = " --require-marker" if require_marker else ""
    return (
        ValidationCommand(
            name="Marker-aware retained-file validation",
            command=f"python .template-sync/scripts/validate_marker.py{marker_suffix}",
        ),
        ValidationCommand(
            name="Downstream instruction-contract validation",
            command=(
                "python .template-sync/scripts/validate_instruction_contracts.py "
                f"--mode downstream{marker_suffix}"
            ),
        ),
        ValidationCommand(
            name="Inline-block consistency",
            command="in-process check: template-sync inline blocks match retained modules",
        ),
        ValidationCommand(
            name="Retained instruction catalog byte comparison",
            command="in-process check: both configured retained catalogs have identical bytes",
        ),
        ValidationCommand(
            name="Retained Markdown relative links",
            command=(
                "in-process check: retained Markdown links respect module selection "
                "and protected target presence"
            ),
        ),
        ValidationCommand(
            name="Protected guide references",
            command=(
                "in-process check: protected-guide section and reference obligations "
                "are pruned or explicitly waived"
            ),
        ),
    )


def load_validated_manifest_context(
    repo_root: Path,
    manifest_path: Path,
    manifest_schema_path: Path,
) -> tuple[set[str], tuple[ManifestMapping, ...]]:
    """Load a schema-valid manifest and return its modules and mappings."""
    manifest = validate_marker.load_yaml_mapping(manifest_path, repo_root)
    manifest_schema = validate_marker.load_json_mapping(manifest_schema_path, repo_root)
    validate_marker.validate_schema(manifest, manifest_schema, manifest_path, repo_root)
    module_names, mappings = validate_marker.parse_manifest_mappings(manifest)
    return set(module_names), mappings


def load_validated_marker_context(
    repo_root: Path,
    marker_path: Path,
    marker_schema_path: Path,
    manifest_modules: set[str],
) -> tuple[
    set[str],
    tuple[validate_marker.LocalOverride, ...],
    tuple[validate_marker.DeferredProtectedCandidate, ...],
    tuple[validate_marker.ProtectedFileDecision, ...],
    tuple[validate_marker.ProtectedGuideContractWaiver, ...],
]:
    """Load a schema-valid marker and return parsed downstream state."""
    marker = validate_marker.load_yaml_mapping(marker_path, repo_root)
    marker_schema = validate_marker.load_json_mapping(marker_schema_path, repo_root)
    validate_marker.validate_schema(marker, marker_schema, marker_path, repo_root)
    marker_data = validate_marker.parse_marker_decision_data(marker)
    included_modules = set(marker_data.included_modules)
    local_overrides = marker_data.local_overrides
    deferred_candidates = marker_data.deferred_candidates
    protected_decisions = marker_data.protected_decisions
    unknown_modules = included_modules - manifest_modules
    if unknown_modules:
        raise DownstreamAdoptionValidationError(
            "Marker includes module(s) that are not defined by the manifest: "
            + ", ".join(sorted(unknown_modules))
        )
    return (
        included_modules,
        local_overrides,
        deferred_candidates,
        protected_decisions,
        marker_data.protected_guide_contract_waivers,
    )


def marker_report_failures(report: validate_marker.MarkerValidationReport) -> tuple[str, ...]:
    """Return human-readable failures from marker-aware validation."""
    failures: list[str] = []
    for relative_path in report.unsafe_managed_paths:
        failures.append(f"Template-managed path is a symlink or resolves unsafely: {relative_path}")
    for relative_path, relation in report.leftover_files:
        failures.append(
            f"Excluded-module leftover is present: {relative_path} ({relation.description})"
        )
    for relative_path, relation in report.missing_expected_files:
        failures.append(
            f"Retained concrete mapped file is missing: {relative_path} ({relation.description})"
        )
    return tuple(failures)


def marker_report_warnings(report: validate_marker.MarkerValidationReport) -> tuple[str, ...]:
    """Return human-readable warnings from marker-aware validation."""
    warnings: list[str] = []
    for relative_path in report.unsafe_local_paths:
        warnings.append(
            f"Git-visible local path is a symlink or resolves unsafely: {relative_path}"
        )
    # Bound the per-path warnings to the same sample size validate_marker.py
    # prints, so a downstream repo with a large unrecorded set cannot flood the
    # aggregate adoption report or CI logs.
    unrecorded_limit = validate_marker.UNRECORDED_LOCAL_PATH_LIMIT
    sampled_unrecorded = report.unrecorded_local_paths[:unrecorded_limit]
    for relative_path in sampled_unrecorded:
        warnings.append(
            f"Git-visible path is neither template-managed nor recorded in template_sync.local_path_ownership: {relative_path}"
        )
    remaining_unrecorded = len(report.unrecorded_local_paths) - len(sampled_unrecorded)
    if remaining_unrecorded > 0:
        warnings.append(
            f"... and {remaining_unrecorded} more unrecorded Git-visible local path(s) not shown."
        )
    return tuple(warnings)


def retained_support_file_failures(repo_root: Path, included_modules: set[str]) -> tuple[str, ...]:
    """Report missing retained support files after checking their exact spelling."""
    if "template-sync-support" not in included_modules:
        return ()
    required_paths = (*REQUIRED_TEMPLATE_SYNC_SUPPORT_FILES, *REQUIRED_TEMPLATE_SYNC_SCHEMA_FILES)
    try:
        instruction_contract_core.refuse_misspelled_inputs(repo_root, required_paths)
    except instruction_contract_core.InstructionContractValidationError as error:
        raise DownstreamAdoptionValidationError(str(error)) from error

    failures: list[str] = []
    for relative_path in required_paths:
        path = validate_marker.resolve_repo_path(repo_root, relative_path)
        if not path.is_file():
            failures.append(f"Retained template-sync support file is missing: {relative_path}")
    return tuple(failures)


def instruction_contract_report_items(
    *,
    repo_root: Path,
    contracts_path: Path,
    contracts_schema_path: Path,
    marker_path: Path,
    marker_schema_path: Path,
    manifest_path: Path,
    manifest_schema_path: Path,
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...], int | None]:
    """Return downstream contract findings and any explanation position."""
    manifest_modules = validate_instruction_contracts.load_manifest_modules(
        manifest_path,
        manifest_schema_path,
        repo_root,
    )
    contracts_document = validate_instruction_contracts.load_schema_validated_yaml(
        contracts_path,
        contracts_schema_path,
        repo_root,
    )
    contracts = validate_instruction_contracts.parse_contracts(
        contracts_document,
        manifest_modules,
    )
    protected_guide_section_obligations = (
        validate_instruction_contracts.parse_protected_guide_section_obligations(
            contracts_document,
            manifest_modules,
        )
    )
    included_modules, protected_decisions, waivers, protected_guide_waivers = (
        validate_instruction_contracts.load_marker_for_downstream(
            marker_path,
            marker_schema_path,
            manifest_modules,
            repo_root,
        )
    )
    report = validate_instruction_contracts.validate_contracts(
        mode="downstream",
        repo_root=repo_root,
        contracts=contracts,
        protected_guide_section_obligations=protected_guide_section_obligations,
        included_modules=included_modules,
        protected_decisions=protected_decisions,
        waivers=waivers,
        protected_guide_waivers=protected_guide_waivers,
        required_phrase_mode=validate_instruction_contracts.marker_required_phrase_mode(
            validate_instruction_contracts.load_marker_instruction_profile(repo_root), "downstream"
        ),
    )

    failures: list[str] = []
    for missing_file in report.missing_files:
        failures.append(
            "Required downstream instruction contract file is absent without "
            f"authorized removal: {missing_file.path}"
        )
    for missing_anchor in report.missing_anchors:
        failures.append(
            "Required downstream instruction contract anchor is missing: "
            f"{missing_anchor.path}: {missing_anchor.anchor_type}: {missing_anchor.anchor}"
        )
    explanation_after = None
    if report.required_phrase_mode == "rendered" and any(
        anchor.anchor_type == "phrase" for anchor in report.missing_anchors
    ):
        explanation_after = len(failures)
    for diagnostic in report.rendered_phrase_diagnostics:
        location = f"{diagnostic.path}: " if diagnostic.path is not None else ""
        failures.append(f"{location}{diagnostic.message}")
    failures.extend(finding.render() for finding in report.raw_html_findings)
    for stale_section in report.stale_protected_guide_sections:
        failures.append(
            "Protected guide section requires owner review for excluded module(s): "
            f"{stale_section.path}: {stale_section.contract_key}: "
            f"{stale_section.anchor_type}: {stale_section.anchor} "
            f"(target modules: {', '.join(stale_section.target_modules)})"
        )

    waiver_items: list[str] = []
    for waiver in report.applied_waivers:
        waiver_items.append(
            "Instruction contract waiver: "
            f"{waiver.path}: {waiver.anchor} "
            f"(basis: {waiver.authorization_basis}; reason: {waiver.reason})"
        )
    for authorized_removal in report.authorized_removals:
        waiver_items.append(
            "Authorized protected instruction-file removal: "
            f"{authorized_removal.path} "
            f"(basis: {authorized_removal.authorization_basis}; "
            f"scope: {authorized_removal.authorized_scope}; "
            f"reason: {authorized_removal.reason})"
        )
    for protected_guide_waiver in report.applied_protected_guide_waivers:
        target_details = []
        if protected_guide_waiver.target_path is not None:
            target_details.append(f"target_path: {protected_guide_waiver.target_path}")
        if protected_guide_waiver.target_module is not None:
            target_details.append(f"target_module: {protected_guide_waiver.target_module}")
        target_suffix = "; " + "; ".join(target_details) if target_details else ""
        waiver_items.append(
            "Protected guide contract waiver: "
            f"{protected_guide_waiver.path}: {protected_guide_waiver.contract_key}{target_suffix} "
            f"(basis: {protected_guide_waiver.authorization_basis}; "
            f"reason: {protected_guide_waiver.reason})"
        )

    warnings = (*report.warnings, *report.unapplied_waiver_advisories)
    return tuple(failures), warnings, tuple(waiver_items), explanation_after


def retained_relation(
    relative_path: str,
    mappings: tuple[ManifestMapping, ...],
    included_modules: set[str],
) -> PathRelation | None:
    """Return the selected retained relation for a path, if any."""
    relation = validate_marker.selected_relation_for_path(relative_path, mappings)
    if relation is None or not relation.is_retained_by(included_modules):
        return None
    return relation


def compare_instruction_catalogs(
    repo_root: Path,
    mappings: tuple[ManifestMapping, ...],
    included_modules: set[str],
) -> InstructionCatalogComparison:
    """Compare safe raw catalog bytes only when both fixed paths are retained.

    Content choices, including SKIP and MERGE, do not change applicability.
    Missing or unsafe retained inputs are failures, never equality successes.
    For example, a schema-valid paragraph edit in either retained catalog
    produces an applicable result with a byte-mismatch failure. An excluded
    catalog instead produces an inapplicable result with no failures.
    """
    if any(
        retained_relation(path, mappings, included_modules) is None
        for path in INSTRUCTION_CATALOG_PATHS
    ):
        return InstructionCatalogComparison(False, ())

    try:
        instruction_contract_core.refuse_misspelled_inputs(repo_root, INSTRUCTION_CATALOG_PATHS)
    except instruction_contract_core.InstructionContractValidationError as error:
        return InstructionCatalogComparison(True, (str(error),))

    paths: list[tuple[str, Path]] = []
    for relative_path in INSTRUCTION_CATALOG_PATHS:
        candidate = repo_root / relative_path
        try:
            path = validate_marker.resolve_repo_path(repo_root, relative_path)
            if path != candidate or candidate.is_symlink() or not path.is_file():
                return InstructionCatalogComparison(
                    True,
                    (
                        f"Instruction catalog comparison requires a regular contained file: {relative_path}",
                    ),
                )
        except OSError, validate_marker.MarkerValidationError:
            return InstructionCatalogComparison(
                True,
                (f"Instruction catalog comparison cannot safely access: {relative_path}",),
            )
        paths.append((relative_path, path))

    contents: list[bytes] = []
    for relative_path, path in paths:
        try:
            contents.append(path.read_bytes())
        except OSError as error:
            error_summary = f"{type(error).__name__}: {error.strerror or 'I/O error'}"
            return InstructionCatalogComparison(
                True,
                (f"Unable to read retained instruction catalog {relative_path}: {error_summary}",),
            )
    if contents[0] != contents[1]:
        return InstructionCatalogComparison(
            True,
            (
                (
                    f"Instruction catalog byte mismatch: "
                    f"{INSTRUCTION_CATALOG_PATHS[0]} and {INSTRUCTION_CATALOG_PATHS[1]}. "
                    f"Review the differences and obtain required protected-file authorization "
                    f"before reconciling catalog content."
                ),
            ),
        )
    return InstructionCatalogComparison(True, ())


def retained_markdown_spelling(
    source_path: str, mappings: tuple[ManifestMapping, ...], included_modules: set[str]
) -> str | None:
    """Return the retained Markdown source's exact Git path spelling."""
    if not has_file_extension(source_path, MARKDOWN_FILE_SUFFIXES):
        return None
    spelling = git_path_spelling(source_path)
    return spelling if retained_relation(spelling, mappings, included_modules) is not None else None


def iter_present_safe_files(
    repo_root: Path,
    mappings: tuple[ManifestMapping, ...],
    included_modules: set[str],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return safely discoverable files and the independent inventory errors."""
    errors: list[str] = []
    try:
        present_paths = set(validate_marker.git_present_paths(repo_root))
    except (validate_marker.MarkerValidationError, OSError, UnicodeError) as error:
        present_paths = set()
        detail = (
            instruction_contract_support.os_error_summary(error)
            if isinstance(error, OSError)
            else str(error)[:500]
        )
        errors.append(f"Working-tree Git inventory: {detail}")
    repository_files, _skipped_symlinks = validate_marker.iter_safe_repository_files(repo_root)
    markdown_sources = {
        spelling: path
        for path in repository_files
        if (spelling := retained_markdown_spelling(path, mappings, included_modules)) is not None
    }
    try:
        exact_markdown_sources = selected_git_paths(repo_root, set(markdown_sources), set())
    except instruction_contract_core.InstructionContractValidationError as error:
        errors.append(str(error))
    else:
        present_paths.difference_update(markdown_sources.values())
        present_paths.update(markdown_sources[spelling] for spelling in exact_markdown_sources)
    return (
        tuple(path for path in repository_files if path in present_paths),
        tuple(errors),
    )


def validate_inline_blocks(
    repo_root: Path,
    relative_paths: Iterable[str],
    included_modules: set[str],
    *,
    prepared_sources: dict[str, str] | None = None,
) -> tuple[InlineBlockFailure, ...]:
    """Validate template-sync inline block families against retained modules."""
    failures: list[InlineBlockFailure] = []
    for relative_path in relative_paths:
        if prepared_sources is not None and relative_path in prepared_sources:
            text = prepared_sources[relative_path]
        else:
            path = validate_marker.resolve_repo_path(repo_root, relative_path)
            try:
                text = path.read_text(encoding="utf-8")
            except OSError as error:
                error_summary = f"{type(error).__name__}: {error.strerror or 'I/O error'}"
                failures.append(
                    InlineBlockFailure(
                        path=relative_path,
                        line_number=0,
                        message=f"Unable to read retained file for inline blocks: {error_summary}",
                    )
                )
                continue

        try:
            blocks = collect_live_inline_block_spans(
                text,
                relative_path=relative_path,
            )
        except InlineBlockError as error:
            # Store the bare message: the renderer prepends "{path}:{line}: "
            # itself, so str(error) (which already embeds that prefix) would
            # duplicate the location in the final output.
            failures.append(
                InlineBlockFailure(
                    path=relative_path,
                    line_number=error.line_number or 0,
                    message=error.message,
                )
            )
            continue

        for block in blocks:
            marker_name = block.marker_name
            module_requirement = inline_block_module_requirement(marker_name)
            if module_requirement is None:
                failures.append(
                    InlineBlockFailure(
                        path=relative_path,
                        line_number=block.line_number,
                        message=f"Unknown template-sync inline marker family: {marker_name}",
                    )
                )
            elif marker_name in INLINE_BLOCK_ANY_MODULES:
                # OR-retention: the block is valid while at least one named module
                # is included, and is stale only when every named module is excluded.
                if module_requirement.isdisjoint(included_modules):
                    excluded = ", ".join(sorted(module_requirement))
                    failures.append(
                        InlineBlockFailure(
                            path=relative_path,
                            line_number=block.line_number,
                            message=(
                                f"Inline block {marker_name} remains but requires at "
                                f"least one of the excluded module(s): {excluded}"
                            ),
                        )
                    )
            elif not module_requirement.issubset(included_modules):
                excluded = ", ".join(sorted(module_requirement - included_modules))
                failures.append(
                    InlineBlockFailure(
                        path=relative_path,
                        line_number=block.line_number,
                        message=(
                            f"Inline block {marker_name} remains but requires "
                            f"excluded module(s): {excluded}"
                        ),
                    )
                )

    return tuple(failures)


def markdown_link_targets_outside_fences(path: Path) -> tuple[tuple[int, str], ...]:
    """Return Markdown link targets using the shared fence-aware matcher."""
    return instruction_contract_core.markdown_link_targets_from_text(
        path.read_text(encoding="utf-8", newline="")
    )


normalize_markdown_target = instruction_contract_core.normalize_markdown_target
resolve_relative_markdown_target = instruction_contract_core.resolve_relative_markdown_target


def split_adoption_destination(target: str) -> SplitResult | None:
    """Ignore malformed external authorities in this local-link scan."""
    try:
        return instruction_contract_core.split_markdown_destination(target)
    except ValueError:
        decoded = instruction_contract_core.decode_markdown_destination(target)
        if decoded.startswith("//") or re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", decoded):
            return None
        raise


def protected_link_target_path(source_spelling: str, decoded_path: str) -> str | None:
    """Normalize a local protected target using the source's Git path spelling."""
    if not decoded_path or decoded_path.startswith("//"):
        return None
    target = posixpath.normpath(
        decoded_path[1:]
        if decoded_path.startswith("/")
        else posixpath.join(posixpath.dirname(source_spelling), decoded_path)
    )
    if target in {".", ".."} or target.startswith("../"):
        return None
    if is_protected_instruction_path(target) or is_protected_instruction_path(target + "/"):
        return target
    return None


def retained_protected_relation(
    target: str,
    mappings: tuple[ManifestMapping, ...],
    included_modules: set[str],
) -> PathRelation | None:
    """Find the retained manifest relation for a normalized protected target."""
    direct = validate_marker.selected_relation_for_path(target, mappings)
    if direct is not None and direct.is_retained_by(included_modules):
        return direct
    if any(mapping.is_concrete and mapping.pattern == target for mapping in mappings):
        return None
    retained_mappings = tuple(
        mapping
        for mapping in mappings
        if mapping.requires_all.issubset(included_modules)
        and (not mapping.requires_any or not mapping.requires_any.isdisjoint(included_modules))
    )
    return directory_prefix_relation(target, retained_mappings)


def validate_retained_markdown_links(
    repo_root: Path,
    relative_paths: Iterable[str],
    mappings: tuple[ManifestMapping, ...],
    included_modules: set[str],
    local_overrides: tuple[validate_marker.LocalOverride, ...],
    *,
    prepared_sources: dict[str, str] | None = None,
    pending_retained_targets: list[MarkdownLinkFailure] | None = None,
) -> tuple[MarkdownLinkFailure, ...]:
    """Report excluded links and collect links that need retained-target inventory."""
    check_unmapped_directories = (
        pending_retained_targets is not None
        and "agent-instructions" in included_modules
        and retained_protected_relation(GITHUB_INSTRUCTION_DIRECTORY, mappings, included_modules)
        is not None
    )
    failures: list[MarkdownLinkFailure] = []
    for relative_path in relative_paths:
        source_spelling = retained_markdown_spelling(relative_path, mappings, included_modules)
        if source_spelling is None:
            continue
        check_excluded = not validate_marker.is_locally_overridden(source_spelling, local_overrides)
        if not check_excluded and pending_retained_targets is None:
            continue

        try:
            if prepared_sources is None:
                path = validate_marker.resolve_repo_path(repo_root, relative_path)
                targets = markdown_link_targets_outside_fences(path)
            else:
                targets = instruction_contract_core.markdown_link_targets_from_text(
                    prepared_sources[relative_path]
                )
        except OSError as error:
            error_summary = f"{type(error).__name__}: {error.strerror or 'I/O error'}"
            failures.append(
                MarkdownLinkFailure(
                    path=source_spelling,
                    line_number=0,
                    target="<unreadable>",
                    target_path=f"Unable to read retained Markdown file: {error_summary}",
                    relation=validate_marker.PathRelation(
                        patterns=(),
                        requires_all=frozenset(),
                        requires_any=frozenset(),
                    ),
                    source_read_error=error_summary,
                )
            )
            continue

        for line_number, target in targets:
            destination = split_adoption_destination(target)
            if (
                destination is None
                or destination.scheme
                or destination.netloc
                or target.startswith("#")
            ):
                continue
            if pending_retained_targets is not None:
                decoded_path = unquote(destination.path, errors="surrogateescape")
                protected_path = protected_link_target_path(source_spelling, decoded_path)
                if protected_path is not None:
                    relation = retained_protected_relation(
                        protected_path, mappings, included_modules
                    )
                    unmapped_directory = (
                        relation is None
                        and check_unmapped_directories
                        and decoded_path.endswith("/")
                        and protected_path.startswith(GITHUB_INSTRUCTION_DIRECTORY + "/")
                        and validate_marker.selected_relation_for_path(protected_path, mappings)
                        is None
                        and not manifest_covers_directory(protected_path, mappings)
                    )
                    if relation is not None or unmapped_directory:
                        pending_retained_targets.append(
                            MarkdownLinkFailure(
                                path=source_spelling,
                                line_number=line_number,
                                target=target,
                                target_path=protected_path,
                                relation=relation,
                            )
                        )
            if not check_excluded:
                continue
            target_path = resolve_relative_markdown_target(source_spelling, target)
            if target_path is None:
                continue
            target_relation = validate_marker.selected_relation_for_path(target_path, mappings)
            if target_relation is None or target_relation.is_retained_by(included_modules):
                continue
            failures.append(
                MarkdownLinkFailure(
                    path=source_spelling,
                    line_number=line_number,
                    target=target,
                    target_path=target_path,
                    relation=target_relation,
                )
            )
    return tuple(failures)


def markdown_read_display_text(text: str) -> str:
    """Keep the path and reason of a read diagnostic on one terminal line."""
    pieces: list[str] = []
    for char in text:
        if char.isprintable():
            pieces.append(char.replace("\\", "\\\\"))
        elif ord(char) <= 0xFF:
            pieces.append(f"\\x{ord(char):02x}")
        else:
            pieces.append(char.encode("unicode_escape").decode("ascii"))
    encoding = sys.stdout.encoding or "utf-8"
    return "".join(pieces).encode(encoding, errors="backslashreplace").decode(encoding)


def markdown_read_failure(relative_path: str, detail: str) -> MarkdownLinkFailure:
    """Keep a typed read failure distinct from a genuine link."""
    return MarkdownLinkFailure(
        path=relative_path,
        line_number=0,
        target="<unreadable>",
        target_path=f"Unable to read retained Markdown file: {detail}",
        relation=PathRelation(patterns=(), requires_all=frozenset(), requires_any=frozenset()),
        source_read_error=detail,
    )


def scan_adoption_sources(
    repo_root: Path,
    relative_paths: Iterable[str],
    mappings: tuple[ManifestMapping, ...],
    included_modules: set[str],
    local_overrides: tuple[validate_marker.LocalOverride, ...],
) -> tuple[
    tuple[InlineBlockFailure, ...], tuple[MarkdownLinkFailure, ...], tuple[MarkdownLinkFailure, ...]
]:
    """Consume one retained Markdown snapshot before reading the next source."""
    inline_failures: list[InlineBlockFailure] = []
    read_failures: list[MarkdownLinkFailure] = []
    link_failures: list[MarkdownLinkFailure] = []
    pending_retained_targets: list[MarkdownLinkFailure] = []
    for relative_path in relative_paths:
        source_spelling = retained_markdown_spelling(relative_path, mappings, included_modules)
        if source_spelling is None:
            inline_failures.extend(
                validate_inline_blocks(repo_root, (relative_path,), included_modules)
            )
            continue
        try:
            text = instruction_contract_core.read_instruction_file(
                repo_root,
                relative_path,
                preserve_newlines=True,
            )
            if text is None:
                raise DownstreamAdoptionValidationError("Source is no longer present.")
            if "\0" in text:
                raise DownstreamAdoptionValidationError(
                    "Retained Markdown contains a NUL character."
                )
        except OSError as error:
            read_failures.append(
                markdown_read_failure(
                    source_spelling, instruction_contract_support.os_error_summary(error)
                )
            )
            continue
        except (
            DownstreamAdoptionValidationError,
            instruction_contract_core.InstructionContractValidationError,
            instruction_contract_support.TemplateSyncMaterializationError,
        ) as error:
            cause = error.__cause__
            detail = (
                instruction_contract_support.os_error_summary(cause)
                if isinstance(cause, OSError)
                else str(error)
            )
            read_failures.append(markdown_read_failure(source_spelling, detail))
            continue
        prepared = {relative_path: text.removeprefix("\ufeff")}
        source_inline = validate_inline_blocks(
            repo_root,
            (relative_path,),
            included_modules,
            prepared_sources=prepared,
        )
        inline_failures.extend(replace(failure, path=source_spelling) for failure in source_inline)
        link_failures.extend(
            validate_retained_markdown_links(
                repo_root,
                (relative_path,),
                mappings,
                included_modules,
                local_overrides,
                prepared_sources=prepared,
                pending_retained_targets=pending_retained_targets,
            )
        )
        del text, prepared
    return tuple(inline_failures), (*read_failures, *link_failures), tuple(pending_retained_targets)


def protected_guide_reference_obligation_applies(
    obligation: validate_instruction_contracts.ProtectedGuideReferenceObligation,
    mappings: tuple[ManifestMapping, ...],
    included_modules: set[str],
) -> bool:
    """Return whether a protected-guide reference obligation is stale downstream."""
    if retained_relation(obligation.path, mappings, included_modules) is None:
        return False
    if obligation.target_path is not None:
        target_relation = validate_marker.selected_relation_for_path(
            obligation.target_path,
            mappings,
        )
        # An excluded target_path is stale on its own. A retained target_path does
        # not clear the obligation: fall through to the target_modules check so a
        # reference whose target modules are all excluded is still flagged (for
        # example, the path lingers via a local override while the modules it
        # documents are gone).
        if target_relation is not None and not target_relation.is_retained_by(included_modules):
            return True
    return validate_instruction_contracts.protected_guide_obligation_applies(
        obligation.target_modules,
        included_modules,
    )


def protected_guide_markdown_reference_findings(
    *,
    repo_root: Path,
    obligation: validate_instruction_contracts.ProtectedGuideReferenceObligation,
    mappings: tuple[ManifestMapping, ...],
    included_modules: set[str],
) -> tuple[ProtectedGuideReferenceFinding, ...]:
    """Preserve marker path applicability while sharing reference matching."""
    if obligation.target_path is None:
        return ()
    if not has_file_extension(obligation.path, MARKDOWN_FILE_SUFFIXES):
        return ()
    if retained_relation(obligation.path, mappings, included_modules) is None:
        return ()
    target_relation = validate_marker.selected_relation_for_path(obligation.target_path, mappings)
    if target_relation is None or target_relation.is_retained_by(included_modules):
        return ()
    return instruction_contract_core.protected_guide_reference_findings(
        repo_root=repo_root, obligation=obligation
    )


protected_guide_token_reference_findings = (
    instruction_contract_core.protected_guide_reference_findings
)


def protected_guide_reference_report_items(
    *,
    repo_root: Path,
    contracts_path: Path,
    contracts_schema_path: Path,
    manifest_modules: set[str],
    mappings: tuple[ManifestMapping, ...],
    included_modules: set[str],
    protected_guide_waivers: tuple[validate_marker.ProtectedGuideContractWaiver, ...],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return failures and waiver items for protected-guide reference obligations."""
    contracts_document = validate_instruction_contracts.load_schema_validated_yaml(
        contracts_path,
        contracts_schema_path,
        repo_root,
    )
    obligations = validate_instruction_contracts.parse_protected_guide_reference_obligations(
        contracts_document,
        manifest_modules,
    )

    failures: list[str] = []
    waiver_items: list[str] = []
    applied_waivers: list[validate_marker.ProtectedGuideContractWaiver] = []
    for obligation in obligations:
        if not protected_guide_reference_obligation_applies(
            obligation,
            mappings,
            included_modules,
        ):
            continue
        if obligation.reference_kind == "markdown-relative-link":
            findings = protected_guide_markdown_reference_findings(
                repo_root=repo_root,
                obligation=obligation,
                mappings=mappings,
                included_modules=included_modules,
            )
        else:
            findings = protected_guide_token_reference_findings(
                repo_root=repo_root,
                obligation=obligation,
            )
        if not findings:
            continue

        waiver = validate_instruction_contracts.find_protected_guide_waiver(
            protected_guide_waivers,
            path=obligation.path,
            contract_key=obligation.key,
            target_modules=obligation.target_modules,
            target_path=obligation.target_path,
        )
        if waiver is not None:
            applied_waivers.append(waiver)
            continue

        for finding in findings:
            line = f":{finding.line_number}" if finding.line_number else ""
            target_path = f" -> {finding.target_path}" if finding.target_path is not None else ""
            failures.append(
                "Protected guide reference requires owner review for excluded module(s): "
                f"{finding.path}{line}: {finding.contract_key}: "
                f"{finding.reference_kind}: {finding.target}{target_path} "
                f"(target modules: {', '.join(finding.target_modules)})"
            )

    for waiver in dict.fromkeys(applied_waivers):
        target_details = []
        if waiver.target_path is not None:
            target_details.append(f"target_path: {waiver.target_path}")
        if waiver.target_module is not None:
            target_details.append(f"target_module: {waiver.target_module}")
        target_suffix = "; " + "; ".join(target_details) if target_details else ""
        waiver_items.append(
            "Protected guide contract waiver: "
            f"{waiver.path}: {waiver.contract_key}{target_suffix} "
            f"(basis: {waiver.authorization_basis}; reason: {waiver.reason})"
        )
    return tuple(failures), tuple(waiver_items)


def local_override_waiver_items(
    local_overrides: tuple[validate_marker.LocalOverride, ...],
) -> tuple[str, ...]:
    """Return visible waiver items for marker local overrides."""
    return tuple(
        "Local override: "
        f"{local_override.path}{'/' if local_override.is_directory else ''} "
        f"({local_override.default_decision}; reason: {local_override.reason})"
        for local_override in local_overrides
    )


def deferred_items(
    candidates: tuple[validate_marker.DeferredProtectedCandidate, ...],
) -> tuple[str, ...]:
    """Return visible deferred protected-file candidate items."""
    return tuple(
        f"{candidate.path} at {candidate.source_commit}: {candidate.reason}"
        for candidate in candidates
    )


def protected_decision_items(
    protected_decisions: tuple[validate_marker.ProtectedFileDecision, ...],
) -> tuple[str, ...]:
    """Return visible protected-file decision items."""
    items: list[str] = []
    for decision in protected_decisions:
        details = [f"{decision.path}: {decision.decision}"]
        if decision.adoption_mode is not None:
            details.append(f"adoption_mode={decision.adoption_mode}")
        if decision.authorization_basis is not None:
            details.append(f"authorization_basis={decision.authorization_basis}")
        if decision.authorized_scope is not None:
            details.append(f"authorized_scope={decision.authorized_scope}")
        if decision.tailored_authorization_basis is not None:
            details.append(f"tailored_authorization_basis={decision.tailored_authorization_basis}")
        if decision.reason is not None:
            details.append(f"reason={decision.reason}")
        items.append("; ".join(details))
    return tuple(items)


def build_report(
    *,
    repo_root: Path,
    marker_path: Path,
    manifest_path: Path,
    marker_schema_path: Path,
    manifest_schema_path: Path,
    contracts_path: Path,
    contracts_schema_path: Path,
    require_marker: bool,
) -> DownstreamAdoptionReport:
    """Build the aggregate downstream adoption validation report."""
    commands = validation_commands(require_marker)
    failures: list[str] = []
    warnings: list[str] = []
    waivers: list[str] = []
    deferred: list[str] = []
    protected_decisions: list[str] = []

    try:
        marker_report = validate_marker.validate_marker_state(
            repo_root=repo_root,
            marker_path=marker_path,
            manifest_path=manifest_path,
            marker_schema_path=marker_schema_path,
            manifest_schema_path=manifest_schema_path,
        )
        manifest_modules, mappings = load_validated_manifest_context(
            repo_root,
            manifest_path,
            manifest_schema_path,
        )
        (
            included_modules,
            local_overrides,
            deferred_candidates,
            parsed_protected_decisions,
            protected_guide_waivers,
        ) = load_validated_marker_context(
            repo_root,
            marker_path,
            marker_schema_path,
            manifest_modules,
        )
    except (validate_marker.MarkerValidationError, DownstreamAdoptionValidationError) as error:
        failures.append(f"Marker-aware validation: {error}")
        return DownstreamAdoptionReport(
            retained_modules=(),
            excluded_modules=(),
            failures=tuple(failures),
            warnings=(),
            waivers=(),
            deferred_items=(),
            protected_decisions=(),
            commands_considered=commands,
        )

    failures.extend(marker_report_failures(marker_report))
    catalog_comparison = compare_instruction_catalogs(repo_root, mappings, included_modules)
    failures.extend(catalog_comparison.failures)
    warnings.extend(marker_report_warnings(marker_report))
    failures.extend(retained_support_file_failures(repo_root, included_modules))
    waivers.extend(local_override_waiver_items(local_overrides))
    deferred.extend(deferred_items(deferred_candidates))
    protected_decisions.extend(protected_decision_items(parsed_protected_decisions))

    rendered_phrase_explanation_after = None
    try:
        (
            contract_failures,
            contract_warnings,
            contract_waivers,
            explanation_after,
        ) = instruction_contract_report_items(
            repo_root=repo_root,
            contracts_path=contracts_path,
            contracts_schema_path=contracts_schema_path,
            marker_path=marker_path,
            marker_schema_path=marker_schema_path,
            manifest_path=manifest_path,
            manifest_schema_path=manifest_schema_path,
        )
        if explanation_after is not None:
            rendered_phrase_explanation_after = len(failures) + explanation_after
        failures.extend(contract_failures)
        warnings.extend(contract_warnings)
        waivers.extend(contract_waivers)
    except (
        validate_marker.MarkerValidationError,
        validate_instruction_contracts.InstructionContractValidationError,
    ) as error:
        failures.append(f"Downstream instruction-contract validation: {error}")

    present_files, inventory_errors = iter_present_safe_files(repo_root, mappings, included_modules)
    inline_failures, markdown_link_failures, pending = scan_adoption_sources(
        repo_root,
        present_files,
        mappings,
        included_modules,
        local_overrides,
    )
    pending_targets = {item.inventory_target for item in pending}
    if pending_targets and not inventory_errors:
        concrete = {mapping.pattern for mapping in mappings if mapping.is_concrete}
        try:
            visible_targets = selected_git_paths(
                repo_root,
                pending_targets & concrete,
                pending_targets - concrete,
            )
        except instruction_contract_core.InstructionContractValidationError as error:
            inventory_errors += (str(error),)
        else:
            markdown_link_failures += tuple(
                replace(item, missing_target=True)
                for item in pending
                if item.inventory_target not in visible_targets
            )
    for inventory_error in inventory_errors:
        failures.append(
            f"Retained Markdown Git inventory failed: {markdown_read_display_text(inventory_error)}"
        )
    for failure in inline_failures:
        line = f":{failure.line_number}" if failure.line_number else ""
        path = markdown_read_display_text(failure.path)
        message = markdown_read_display_text(failure.message)
        failures.append(f"Inline-block consistency: {path}{line}: {message}")

    for link_failure in markdown_link_failures:
        if link_failure.source_read_error is not None:
            failures.append(
                f"Retained Markdown source read failed: {markdown_read_display_text(link_failure.path)}: "
                f"{markdown_read_display_text(link_failure.source_read_error)}"
            )
            continue

        if link_failure.relation is None:
            label = "Retained Markdown link targets absent instruction directory"
            relation_detail = ""
        else:
            label = (
                "Retained Markdown relative link targets absent protected path"
                if link_failure.missing_target
                else "Retained Markdown relative link targets excluded module(s)"
            )
            relation_detail = f" ({link_failure.relation.description})"
        failures.append(
            f"{label}: {markdown_read_display_text(link_failure.path)}:{link_failure.line_number}: "
            f"{markdown_read_display_text(link_failure.target)} -> "
            f"{markdown_read_display_text(link_failure.target_path)}{relation_detail}"
        )

    try:
        reference_failures, reference_waivers = protected_guide_reference_report_items(
            repo_root=repo_root,
            contracts_path=contracts_path,
            contracts_schema_path=contracts_schema_path,
            manifest_modules=manifest_modules,
            mappings=mappings,
            included_modules=included_modules,
            protected_guide_waivers=protected_guide_waivers,
        )
        failures.extend(reference_failures)
        waivers.extend(reference_waivers)
    except (
        validate_marker.MarkerValidationError,
        validate_instruction_contracts.InstructionContractValidationError,
    ) as error:
        failures.append(f"Protected guide reference validation: {error}")

    return DownstreamAdoptionReport(
        retained_modules=tuple(sorted(included_modules)),
        excluded_modules=tuple(sorted(manifest_modules - included_modules)),
        failures=tuple(failures),
        warnings=tuple(warnings),
        waivers=tuple(waivers),
        deferred_items=tuple(deferred),
        protected_decisions=tuple(protected_decisions),
        commands_considered=commands,
        rendered_phrase_explanation_after=rendered_phrase_explanation_after,
    )


def print_named_section(
    name: str,
    items: Iterable[str],
    *,
    empty_text: str = "None.",
    note: tuple[int, str] | None = None,
) -> None:
    """Print one bullet-list report section."""
    print(f"\n{name}:")
    rendered_items = tuple(items)
    if not rendered_items:
        print(f"  {empty_text}")
        return
    for position, item in enumerate(rendered_items, start=1):
        print(f"  - {item}")
        if note is not None and position == note[0]:
            print(f"  {note[1]}")


def print_report(report: DownstreamAdoptionReport) -> None:
    """Print a human-readable aggregate validation report."""
    if report.has_failures:
        print("Downstream adoption validation failed.")
    elif report.has_waivers:
        print("Downstream adoption validation passed with waivers.")
    else:
        print("Downstream adoption validation passed.")

    phrase_note = (
        (
            report.rendered_phrase_explanation_after,
            instruction_contract_core.RENDERED_REQUIRED_PHRASE_EXPLANATION,
        )
        if report.rendered_phrase_explanation_after is not None
        else None
    )
    print_named_section("Failures", report.failures, note=phrase_note)
    print_named_section("Warnings", report.warnings)
    print_named_section("Waivers", report.waivers)
    print_named_section("Deferred items", report.deferred_items)
    print_named_section("Protected file decisions", report.protected_decisions)
    print_named_section("Retained modules", report.retained_modules)
    print_named_section("Excluded modules", report.excluded_modules)
    print("\nValidation commands considered:")
    for command in report.commands_considered:
        print(f"  - {command.name}: {command.command}")


def fail(message: str) -> NoReturn:
    """Print an error and exit non-zero."""
    print(f"ERROR: {message}", file=sys.stderr)
    raise SystemExit(1)


def main(argv: list[str] | None = None) -> int:
    """Run aggregate downstream adoption validation."""
    args = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        repo_root = validate_marker.resolve_repo_root(args.repo_root)
        try:
            validate_instruction_contracts.refuse_misspelled_marker_inputs(repo_root, args)
        except instruction_contract_core.InstructionContractValidationError as error:
            raise DownstreamAdoptionValidationError(str(error)) from error
        marker_path = validate_marker.resolve_repo_path(repo_root, args.marker)
        manifest_path = validate_marker.resolve_repo_path(repo_root, args.manifest)
        marker_schema_path = validate_marker.resolve_repo_path(repo_root, args.marker_schema)
        manifest_schema_path = validate_marker.resolve_repo_path(repo_root, args.manifest_schema)
        contracts_path = validate_marker.resolve_repo_path(repo_root, args.contracts)
        contracts_schema_path = validate_marker.resolve_repo_path(repo_root, args.contracts_schema)

        if not marker_path.exists():
            marker_relative_path = validate_marker.repository_relative_path(marker_path, repo_root)
            profile = validate_instruction_contracts.load_marker_instruction_profile(repo_root)
            if args.require_marker or (profile is not None and profile["context"] == "downstream"):
                raise DownstreamAdoptionValidationError(
                    f"Marker is required but was not found at {marker_relative_path}."
                )
            print(
                f"No marker found at {marker_relative_path}; "
                "downstream adoption validation skipped."
            )
            return 0

        report = build_report(
            repo_root=repo_root,
            marker_path=marker_path,
            manifest_path=manifest_path,
            marker_schema_path=marker_schema_path,
            manifest_schema_path=manifest_schema_path,
            contracts_path=contracts_path,
            contracts_schema_path=contracts_schema_path,
            require_marker=args.require_marker,
        )
    except (
        validate_marker.MarkerValidationError,
        validate_instruction_contracts.InstructionContractValidationError,
        DownstreamAdoptionValidationError,
    ) as error:
        fail(str(error))

    print_report(report)
    return 1 if report.has_failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
