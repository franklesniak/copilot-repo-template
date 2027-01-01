"""Replace and audit template placeholders through an explicit allowlist.

The helper intentionally avoids broad ``REPO`` or ``github.com`` replacement.
Only the placeholder tokens and GitHub URL shapes defined in this file are
eligible for substitution.
"""

from __future__ import annotations

import argparse
import fnmatch
import importlib
import importlib.util
import inspect
import json
import logging
import os
import re
import shlex
import sys
from collections.abc import Callable, Hashable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import lru_cache
from hashlib import sha256
from heapq import merge
from operator import itemgetter
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import SplitResult, quote, unquote, urlsplit, urlunsplit

LOGGER = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[2]
SPELLING_SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_PLACEHOLDER_MANIFEST_PATH = ".github/template-placeholders.json"
DEFAULT_PLACEHOLDER_MANIFEST_SCHEMA_PATH = "schemas/template-placeholders.schema.json"
DEFAULT_TEMPLATE_SYNC_MANIFEST_PATH = ".template-sync/manifest.yml"
DEFAULT_TEMPLATE_SYNC_MARKER_PATH = ".template-sync/marker.yml"
SCAN_MODE_DEFAULT = "default"
SCAN_MODE_REPORT = "report"
SCAN_MODE_RETAINED_HARD = "retained-hard"
SCAN_MODES = (SCAN_MODE_DEFAULT, SCAN_MODE_REPORT, SCAN_MODE_RETAINED_HARD)
CONTEXT_RETAINED_PATH = "retained-path"
CONTEXT_EXCLUDED_MODULE_PATH = "excluded-module-path"
CONTEXT_LOCAL_OVERRIDE = "local-override"
CONTEXT_TEMPLATE_ONLY_DELETE = "template-only-delete"
CONTEXT_UNKNOWN_PATH = "unknown-path"
DISPOSITION_RETAINED_HARD_FAILURE = "retained-hard-failure"
DISPOSITION_PRUNED_INFORMATIONAL = "pruned-informational"
DISPOSITION_UNKNOWN_OWNER_REVIEW = "unknown-owner-review"
DISPOSITION_WAIVED_INFORMATIONAL = "waived-informational"
WAIVER_STATE_NONE = "none"
WAIVER_STATE_APPLIED = "applied"
WAIVER_STATE_NOT_APPLICABLE = "not-applicable"
TOKEN_STYLE_LITERAL = "literal"
TOKEN_STYLE_OWNER_REPO = "owner-repo-token"
TOKEN_STYLE_GITHUB_URL = "github-url"
GITHUB_URL_PREFIX = "https://github.com/OWNER/REPO"
CONTRIBUTING_QUESTIONS_HEADING = "## Questions or Issues?"
CONDUCT_CONTACT_SENTENCE_PLACEHOLDER = (
    "To report a possible violation, contact us via: [INSERT CONTACT METHOD]"
)
StructuredObject = dict[str, Any]


class PlaceholderError(RuntimeError):
    """Raised when placeholder substitution or scanning cannot complete."""


@lru_cache(maxsize=1)
def installed_spelling_provider() -> ModuleType:
    """Load the exact trusted installation file without consulting module-name caches."""
    path = SPELLING_SCRIPT_DIR / "fixed_input_spelling.py"
    try:
        if path.resolve(strict=True) != path or not path.is_file():
            raise PlaceholderError(
                "Installed fixed-input spelling helper is not a regular local file."
            )
        spec = importlib.util.spec_from_file_location(
            "_installed_replace_template_placeholders_fixed_input_spelling", path
        )
        if spec is None or spec.loader is None:
            raise PlaceholderError("Cannot load the installed fixed-input spelling helper.")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    except (FileNotFoundError, NotADirectoryError) as error:
        raise PlaceholderError(
            "Installed fixed-input spelling helper is missing: "
            ".github/scripts/fixed_input_spelling.py."
        ) from error
    except OSError as error:
        reason = os.strerror(error.errno) if isinstance(error.errno, int) else "I/O error"
        raise PlaceholderError(
            f"Cannot inspect installed input helper .github/scripts: {type(error).__name__}: {reason}."
        ) from error
    return module


def check_fixed_input_spelling(
    repo_root: Path,
    raw_path: str | Path,
    *,
    allow_external: bool = False,
    expand_user: bool = False,
) -> None:
    """Check fixed inputs using only the installed standard-library provider."""
    spelling = installed_spelling_provider()
    try:
        value: str | Path = spelling.checked_input_value(raw_path)
        if expand_user:
            value = Path(value).expanduser()
        spelling.refuse_misspelled_input(repo_root, value, allow_external=allow_external)
    except spelling.FixedInputSpellingError as error:
        raise PlaceholderError(str(error)) from error


@dataclass(frozen=True)
class PlaceholderTokenSpec:
    """One placeholder token declared by the runtime JSON manifest."""

    name: str
    placeholder: str
    replacement_source: str
    replacement_style: str
    finding_kind: str
    paths: tuple[str, ...]


@dataclass(frozen=True)
class ManifestMapping:
    """One path mapping row from the template-sync manifest."""

    pattern: str
    requires_all: frozenset[str]
    requires_any: frozenset[str]


@dataclass(frozen=True)
class PathRelation:
    """The manifest module relation selected for a repository path."""

    patterns: tuple[str, ...]
    requires_all: frozenset[str]
    requires_any: frozenset[str]

    @property
    def description(self) -> str:
        """Return a compact human-readable relation summary."""
        parts: list[str] = []
        if self.requires_all:
            parts.append("requires all: " + ", ".join(sorted(self.requires_all)))
        if self.requires_any:
            parts.append("requires any: " + ", ".join(sorted(self.requires_any)))
        return "; ".join(parts) if parts else "no module relation"

    def is_retained_by(self, included_modules: Iterable[str]) -> bool:
        """Return whether ``included_modules`` satisfies this path relation."""
        included_module_set = set(included_modules)
        if not self.requires_all.issubset(included_module_set):
            return False
        if not self.requires_any:
            return True
        return not self.requires_any.isdisjoint(included_module_set)


@dataclass(frozen=True)
class LocalOverride:
    """A marker or planning local override path."""

    path: str
    is_directory: bool

    def matches(self, relative_path: str) -> bool:
        """Return whether this override applies to ``relative_path``."""
        if relative_path == self.path:
            return True
        return self.is_directory and relative_path.startswith(f"{self.path}/")


@dataclass(frozen=True)
class PlaceholderWaiver:
    """A structured waiver for one narrow placeholder finding scope."""

    path_pattern: str
    token_or_kind: str
    reason: str
    authorization_basis: str
    reviewed_scope: str

    def matches(self, *, relative_path: str, token_name: str | None, finding_kind: str) -> bool:
        """Return whether this waiver covers a finding."""
        token_matches = self.token_or_kind in {finding_kind, token_name}
        return token_matches and fnmatch.fnmatchcase(relative_path, self.path_pattern)


def json_file_mapping(path: Path, display_path: str) -> dict[str, Any]:
    """Load a JSON file that must contain an object."""
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        error_summary = f"{type(error).__name__}: {error.strerror or 'I/O error'}"
        raise PlaceholderError(f"{display_path}: unable to read file ({error_summary}).") from error
    except json.JSONDecodeError as error:
        raise PlaceholderError(f"{display_path}: invalid JSON ({error}).") from error
    if not isinstance(parsed, dict):
        raise PlaceholderError(f"{display_path}: JSON document must be an object.")
    return cast(StructuredObject, parsed)


def string_list_value(value: Any, error_message: str) -> list[str]:
    """Return a validated list of strings from untyped structured data."""
    if not isinstance(value, list):
        raise PlaceholderError(error_message)
    items = cast(list[Any], value)
    if not all(isinstance(item, str) for item in items):
        raise PlaceholderError(error_message)
    return cast(list[str], items)


def safe_repository_path_pattern(value: str, field_name: str) -> str:
    """Validate a manifest repository path pattern."""
    if not value or value.startswith("/") or "\\" in value or "//" in value:
        raise PlaceholderError(f"{field_name} must be a safe repository-relative path.")
    parts = value.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise PlaceholderError(f"{field_name} must not contain empty or traversal segments.")
    return value


def token_path_patterns(
    token: dict[str, Any], path_groups: dict[str, tuple[str, ...]]
) -> tuple[str, ...]:
    """Return normalized path patterns for one manifest token."""
    if "pathPatterns" in token:
        return tuple(
            string_list_value(
                token["pathPatterns"],
                "tokens[].pathPatterns must be a list of strings.",
            )
        )
    raw_group_names = string_list_value(
        token.get("pathGroups"),
        "tokens[] must define pathPatterns or pathGroups.",
    )
    patterns: list[str] = []
    for group_name in raw_group_names:
        group_patterns = path_groups.get(group_name)
        if group_patterns is None:
            raise PlaceholderError(f"Unknown placeholder manifest path group: {group_name}.")
        patterns.extend(group_patterns)
    return tuple(dict.fromkeys(patterns))


def normalized_manifest_path_groups(manifest: dict[str, Any]) -> dict[str, tuple[str, ...]]:
    """Return path groups after structural validation."""
    raw_path_groups = manifest.get("pathGroups")
    if not isinstance(raw_path_groups, dict):
        raise PlaceholderError("Placeholder manifest must define pathGroups.")
    path_groups: dict[str, tuple[str, ...]] = {}
    for group_name, raw_patterns in cast(dict[Any, Any], raw_path_groups).items():
        if not isinstance(group_name, str):
            raise PlaceholderError("Placeholder manifest path group names must be strings.")
        patterns = string_list_value(
            raw_patterns,
            f"pathGroups.{group_name} must be a list of strings.",
        )
        path_groups[group_name] = tuple(
            safe_repository_path_pattern(pattern, f"pathGroups.{group_name}[]")
            for pattern in patterns
        )
    return path_groups


def normalized_manifest_tokens(manifest: dict[str, Any]) -> tuple[PlaceholderTokenSpec, ...]:
    """Return manifest tokens after structural and invariant validation."""
    raw_tokens = manifest.get("tokens")
    if not isinstance(raw_tokens, list):
        raise PlaceholderError("Placeholder manifest must define tokens.")
    path_groups = normalized_manifest_path_groups(manifest)
    replacement_sources = manifest.get("replacementSources")
    if not isinstance(replacement_sources, dict):
        raise PlaceholderError("Placeholder manifest must define replacementSources.")
    raw_finding_kinds = manifest.get("scanFindingKinds", [])
    if not isinstance(raw_finding_kinds, list):
        raw_finding_kinds = []
    finding_kinds: set[str] = set()
    for item in cast(list[Any], raw_finding_kinds):
        if not isinstance(item, dict):
            continue
        raw_kind = cast(StructuredObject, item).get("kind")
        if isinstance(raw_kind, str):
            finding_kinds.add(raw_kind)
    if not finding_kinds:
        raise PlaceholderError("Placeholder manifest must define scanFindingKinds.")

    tokens: list[PlaceholderTokenSpec] = []
    seen_token_paths: set[tuple[str, str]] = set()
    duplicate_token_paths: set[tuple[str, str]] = set()
    for raw_token in cast(list[Any], raw_tokens):
        if not isinstance(raw_token, dict):
            raise PlaceholderError("Each placeholder manifest token must be an object.")
        token = cast(StructuredObject, raw_token)
        name = token.get("name")
        placeholder = token.get("placeholder")
        replacement_source = token.get("replacementSource")
        replacement_style = token.get("replacementStyle")
        finding_kind = token.get("findingKind")
        if not all(
            isinstance(value, str)
            for value in (name, placeholder, replacement_source, replacement_style, finding_kind)
        ):
            raise PlaceholderError(
                "Each placeholder manifest token must define string name, placeholder, "
                "replacementSource, replacementStyle, and findingKind."
            )
        name = cast(str, name)
        placeholder = cast(str, placeholder)
        replacement_source = cast(str, replacement_source)
        replacement_style = cast(str, replacement_style)
        finding_kind = cast(str, finding_kind)
        if replacement_source not in replacement_sources:
            raise PlaceholderError(f"{name}: unknown replacementSource {replacement_source}.")
        if replacement_style not in {
            TOKEN_STYLE_LITERAL,
            TOKEN_STYLE_OWNER_REPO,
            TOKEN_STYLE_GITHUB_URL,
        }:
            raise PlaceholderError(f"{name}: unsupported replacementStyle {replacement_style}.")
        if replacement_style == TOKEN_STYLE_OWNER_REPO and placeholder != "OWNER/REPO":
            raise PlaceholderError(f"{name}: owner-repo-token style requires OWNER/REPO.")
        if replacement_style == TOKEN_STYLE_GITHUB_URL and not placeholder.startswith(
            GITHUB_URL_PREFIX
        ):
            raise PlaceholderError(f"{name}: github-url style requires a GitHub OWNER/REPO URL.")
        if finding_kind not in finding_kinds:
            raise PlaceholderError(f"{name}: unknown findingKind {finding_kind}.")
        paths = tuple(
            safe_repository_path_pattern(pattern, f"{name}.path")
            for pattern in token_path_patterns(token, path_groups)
        )
        for path_pattern in paths:
            key = (placeholder, path_pattern)
            if key in seen_token_paths:
                duplicate_token_paths.add(key)
            seen_token_paths.add(key)
        tokens.append(
            PlaceholderTokenSpec(
                name=name,
                placeholder=placeholder,
                replacement_source=replacement_source,
                replacement_style=replacement_style,
                finding_kind=finding_kind,
                paths=paths,
            )
        )
    if duplicate_token_paths:
        rendered = ", ".join(f"{token} @ {path}" for token, path in sorted(duplicate_token_paths))
        raise PlaceholderError("Duplicate placeholder token/path record(s): " + rendered + ".")
    return tuple(tokens)


def jsonschema_accepts_registry(jsonschema_module: Any) -> bool:
    """Return whether jsonschema_module accepts registry as a validator keyword.

    Inspect Draft202012Validator without constructing it. Accept a keyword-capable
    registry parameter or arbitrary keyword arguments; reject a missing constructor
    or a positional-only registry without keyword support. Return False when
    inspect.signature raises TypeError or ValueError; other failures propagate.
    """
    validator = getattr(jsonschema_module, "Draft202012Validator", None)
    if validator is None:
        return False
    try:
        parameters = inspect.signature(validator).parameters
    except TypeError, ValueError:
        return False
    return any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD
        or (
            parameter.name == "registry"
            and parameter.kind
            in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
        )
        for parameter in parameters.values()
    )


def validate_placeholder_manifest_schema(
    manifest: dict[str, Any],
    schema: dict[str, Any],
    *,
    jsonschema_loader: Callable[[str], Any] = importlib.import_module,
) -> None:
    """Validate manifest against schema when the optional dependency bundle is usable.

    Return None on success or when a bundle ImportError or unavailable registry
    keyword prevents optional full validation. jsonschema_loader loads the primary
    module; used referencing companions load normally. The caller retains its
    standard-library checks. An empty registry prevents external reference retrieval.
    Raise PlaceholderError for a rejected manifest or unresolved reference; other
    constructor and iteration failures propagate.
    """
    try:
        jsonschema_module = jsonschema_loader("jsonschema")
        referencing_module = cast(Any, importlib.import_module("referencing"))
        referencing_errors = cast(Any, importlib.import_module("referencing.exceptions"))
    except ImportError:
        LOGGER.debug(
            "Skipping optional placeholder schema validation because a required schema import is unavailable; continuing standard-library checks."
        )
        return
    if not jsonschema_accepts_registry(jsonschema_module):
        LOGGER.debug(
            "Skipping optional placeholder schema validation because the validator lacks registry support; continuing standard-library checks."
        )
        return
    validator = jsonschema_module.Draft202012Validator(
        schema, registry=referencing_module.Registry()
    )
    try:
        errors = sorted(validator.iter_errors(manifest), key=lambda error: error.json_path)
    except referencing_errors.Unresolvable as error:
        raise PlaceholderError(
            "Unable to resolve a placeholder manifest schema reference."
        ) from error
    if errors:
        messages = "\n".join(f"  - {error.json_path}: {error.message}" for error in errors[:10])
        raise PlaceholderError(f"Placeholder manifest schema validation failed:\n{messages}")


def validate_placeholder_manifest(
    manifest: dict[str, Any],
    *,
    schema: dict[str, Any] | None = None,
    jsonschema_loader: Callable[[str], Any] = importlib.import_module,
) -> None:
    """Validate the placeholder manifest with schema and stdlib fallback checks."""
    if schema is not None:
        validate_placeholder_manifest_schema(
            manifest,
            schema,
            jsonschema_loader=jsonschema_loader,
        )
    if manifest.get("version") != 1:
        raise PlaceholderError("Placeholder manifest version must be 1.")
    normalized_manifest_tokens(manifest)
    _ = renderer_path_group_paths(manifest)


def load_placeholder_manifest(
    *,
    repo_root: Path = REPO_ROOT,
    manifest_path: str = DEFAULT_PLACEHOLDER_MANIFEST_PATH,
    schema_path: str = DEFAULT_PLACEHOLDER_MANIFEST_SCHEMA_PATH,
    jsonschema_loader: Callable[[str], Any] = importlib.import_module,
) -> dict[str, Any]:
    """Load and validate the runtime placeholder manifest."""
    check_fixed_input_spelling(repo_root, manifest_path)
    check_fixed_input_spelling(repo_root, schema_path)
    manifest = json_file_mapping(repo_root / manifest_path, manifest_path)
    schema = json_file_mapping(repo_root / schema_path, schema_path)
    validate_placeholder_manifest(
        manifest,
        schema=schema,
        jsonschema_loader=jsonschema_loader,
    )
    return manifest


def renderer_path_group_paths(manifest: dict[str, Any]) -> dict[str, tuple[str, ...]]:
    """Return renderer path groups expanded to concrete path patterns."""
    path_groups = normalized_manifest_path_groups(manifest)
    raw_renderer_groups = manifest.get("rendererPathGroups")
    if not isinstance(raw_renderer_groups, dict):
        raise PlaceholderError("Placeholder manifest must define rendererPathGroups.")
    rendered: dict[str, tuple[str, ...]] = {}
    for renderer_name, raw_group_names in cast(dict[Any, Any], raw_renderer_groups).items():
        if not isinstance(renderer_name, str):
            raise PlaceholderError("rendererPathGroups names must be strings.")
        group_names = string_list_value(
            raw_group_names,
            f"rendererPathGroups.{renderer_name} must list path groups.",
        )
        paths: list[str] = []
        for group_name in group_names:
            if group_name not in path_groups:
                raise PlaceholderError(f"rendererPathGroups.{renderer_name}: unknown {group_name}.")
            paths.extend(path_groups[group_name])
        rendered[renderer_name] = tuple(dict.fromkeys(paths))
    return rendered


def replacement_source_attribute(manifest: dict[str, Any], source_name: str) -> tuple[str, str]:
    """Return ``(kind, attribute)`` for a replacement source."""
    replacement_sources = manifest.get("replacementSources")
    if not isinstance(replacement_sources, dict):
        raise PlaceholderError("Placeholder manifest must define replacementSources.")
    raw_source = cast(dict[Any, Any], replacement_sources).get(source_name)
    if not isinstance(raw_source, dict):
        raise PlaceholderError(f"Unknown replacement source: {source_name}.")
    source = cast(StructuredObject, raw_source)
    source_kind = source.get("kind")
    attribute = source.get("attribute")
    if not isinstance(source_kind, str) or not isinstance(attribute, str):
        raise PlaceholderError(f"Replacement source {source_name} is malformed.")
    return source_kind, attribute


def owner_repo_token_paths(
    token_specs: tuple[PlaceholderTokenSpec, ...],
) -> tuple[str, ...]:
    """Return the path scope of the ``OWNER/REPO`` token that the renderer requires.

    Args:
        token_specs: Normalized manifest tokens.

    Returns:
        The path patterns declared for the token whose placeholder is ``OWNER/REPO``.

    Raises:
        PlaceholderError: If the placeholder manifest declares no such token, so the
            failure names the manifest contract instead of surfacing as a bare
            ``StopIteration`` or ``IndexError`` at import time.
    """
    for token in token_specs:
        if token.placeholder == "OWNER/REPO":
            return token.paths
    raise PlaceholderError(
        "Placeholder manifest must declare a token whose placeholder is OWNER/REPO."
    )


try:
    PLACEHOLDER_MANIFEST = load_placeholder_manifest()
except PlaceholderError as error:
    if __name__ == "__main__":
        print(f"ERROR: {error}", file=sys.stderr)
        raise SystemExit(1) from error
    raise
PLACEHOLDER_TOKEN_SPECS = normalized_manifest_tokens(PLACEHOLDER_MANIFEST)
PLACEHOLDER_RENDERER_PATHS = renderer_path_group_paths(PLACEHOLDER_MANIFEST)
GITHUB_URL_TOKEN_SPECS = tuple(
    token for token in PLACEHOLDER_TOKEN_SPECS if token.replacement_style == TOKEN_STYLE_GITHUB_URL
)
GITHUB_URL_TOKEN_PATHS = tuple(
    dict.fromkeys(path for token in GITHUB_URL_TOKEN_SPECS for path in token.paths)
)
APPROVED_GITHUB_URL_SUFFIXES = tuple(
    token.placeholder.removeprefix(GITHUB_URL_PREFIX)
    for token in sorted(
        GITHUB_URL_TOKEN_SPECS, key=lambda item: len(item.placeholder), reverse=True
    )
)
OWNER_REPO_TOKEN_PATHS = owner_repo_token_paths(PLACEHOLDER_TOKEN_SPECS)
AZURE_DEVOPS_TOKEN_REPLACEMENT_SPECS = tuple(
    (
        token.name,
        token.placeholder,
        replacement_source_attribute(PLACEHOLDER_MANIFEST, token.replacement_source)[1],
    )
    for token in PLACEHOLDER_TOKEN_SPECS
    if token.replacement_source.startswith("azure_devops.")
)
AZURE_DEVOPS_URL_TOKEN_PATHS = tuple(
    dict.fromkeys(
        path
        for token in PLACEHOLDER_TOKEN_SPECS
        if token.replacement_source.startswith("azure_devops.")
        for path in token.paths
    )
)
TOKEN_REPLACEMENT_SPECS = tuple(
    (
        token.name,
        token.placeholder,
        token.paths,
        replacement_source_attribute(PLACEHOLDER_MANIFEST, token.replacement_source)[1],
    )
    for token in PLACEHOLDER_TOKEN_SPECS
    if not token.replacement_source.startswith("azure_devops.")
    and token.replacement_style != TOKEN_STYLE_GITHUB_URL
)
PACKAGE_METADATA_PATHS = PLACEHOLDER_RENDERER_PATHS["packageMetadata"]

SECURITY_REPORTING_MODES = ("github-private-only", "contact-only", "both")
SECURITY_CONTACT_REQUIRED_MODES = frozenset({"contact-only", "both"})
ISSUE_LABEL_POLICIES = ("existing", "create-manual-follow-up", "omit", "custom")
DISCUSSIONS_POLICIES = (
    "enabled",
    "disabled",
    "deferred-planned-render",
    "deferred-not-rendered",
)
ISSUE_LABEL_FOLLOW_UP_POLICIES = frozenset({"create-manual-follow-up"})
DISCUSSIONS_FOLLOW_UP_POLICIES = frozenset({"deferred-planned-render", "deferred-not-rendered"})
DEFAULT_ISSUE_LABELS = ("bug", "triage")
HOST_PROVIDERS = (
    "github",
    "github-enterprise-server",
    "azure-devops-services",
    "dual",
)
GITHUB_HOST_PROVIDERS = frozenset({"github", "github-enterprise-server", "dual"})
AZURE_DEVOPS_HOST_PROVIDERS = frozenset({"azure-devops-services", "dual"})
AZURE_DEVOPS_BOARDS_POLICIES = ("work-items", "disabled", "manual-follow-up")
AZURE_DEVOPS_PR_TEMPLATE_POLICIES = ("materialize", "disabled", "manual-follow-up")
AZURE_DEVOPS_BRANCH_POLICY_POLICIES = ("required-reviewers", "manual-follow-up", "none")
AZURE_DEVOPS_SECURITY_INTAKE_POLICIES = ("security-contact", "external-process", "manual-follow-up")
AZURE_DEVOPS_SECURITY_PRODUCT_POLICIES = (
    "none",
    "github-advanced-security",
    "github-secret-protection",
    "github-code-security",
    "github-secret-protection-and-code-security",
)
AZURE_DEVOPS_DEPENDENCY_UPDATE_POLICIES = ("none", "renovate", "manual-follow-up")
AZURE_DEVOPS_ARGS_FILE_FIELDS = frozenset(
    {
        "host_provider",
        "azure_devops_organization",
        "azure_devops_organization_url",
        "azure_devops_project",
        "azure_devops_project_url",
        "azure_devops_repository",
        "azure_devops_repository_url",
        "azure_devops_clone_url",
        "azure_devops_default_branch",
        "azure_boards_policy",
        "azure_repos_pr_template_policy",
        "azure_branch_policy_reviewer_guidance",
        "azure_security_intake_policy",
        "azure_security_product_enablement",
        "azure_dependency_update_policy",
    }
)
ARGS_FILE_FORMATS = ("json", "yaml")
ARGS_FILE_EXTENSION_FORMATS = {
    ".json": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
}
SCAN_CLASSIFICATION_ARGS_FILE_FIELDS = frozenset(
    {
        "scan_mode",
        "manifest",
        "marker",
        "retained_modules",
        "retained_modules_csv",
        "local_overrides_file",
        "placeholder_waivers_file",
        "template_only_delete_paths",
    }
)
REPLACE_ARGS_FILE_FIELDS = (
    frozenset(
        {
            "repo_root",
            "repository",
            "github_host",
            "codeowners_owner",
            "conduct_contact",
            "conduct_contact_sentence",
            "security_contact",
            "security_contact_section",
            "security_reporting_mode",
            "issue_label_policy",
            "issue_labels",
            "discussions_policy",
            "collaboration_policy_follow_up_status",
            "vscode_title",
            "package_name",
            "package_description",
            "package_author",
            "package_version",
            "package_keywords",
            "dry_run",
        }
    )
    | AZURE_DEVOPS_ARGS_FILE_FIELDS
    | SCAN_CLASSIFICATION_ARGS_FILE_FIELDS
)
SCAN_ARGS_FILE_FIELDS = (
    frozenset({"repo_root", "repository"}) | SCAN_CLASSIFICATION_ARGS_FILE_FIELDS
)
STRING_ARGS_FILE_FIELDS = (
    frozenset(
        {
            "repo_root",
            "repository",
            "github_host",
            "codeowners_owner",
            "conduct_contact",
            "conduct_contact_sentence",
            "security_contact",
            "security_contact_section",
            "security_reporting_mode",
            "issue_label_policy",
            "discussions_policy",
            "collaboration_policy_follow_up_status",
            "vscode_title",
            "package_name",
            "package_description",
            "package_author",
            "package_version",
        }
    )
    | AZURE_DEVOPS_ARGS_FILE_FIELDS
    | frozenset(
        {
            "scan_mode",
            "manifest",
            "marker",
            "retained_modules_csv",
            "local_overrides_file",
            "placeholder_waivers_file",
        }
    )
)
LIST_STRING_ARGS_FILE_FIELDS = frozenset(
    {
        "issue_labels",
        "package_keywords",
        "retained_modules",
        "template_only_delete_paths",
    }
)
BOOLEAN_ARGS_FILE_FIELDS = frozenset({"dry_run"})
REPLACE_CLI_FLAGS = {
    "repo_root": ("--repo-root",),
    "host_provider": ("--host-provider",),
    "repository": ("--repository",),
    "github_host": ("--github-host",),
    "codeowners_owner": ("--codeowners-owner",),
    "conduct_contact": ("--conduct-contact",),
    "conduct_contact_sentence": ("--conduct-contact-sentence",),
    "security_contact": ("--security-contact",),
    "security_contact_section": ("--security-contact-section",),
    "security_reporting_mode": ("--security-reporting-mode",),
    "issue_label_policy": ("--issue-label-policy",),
    "issue_labels": ("--issue-label",),
    "discussions_policy": ("--discussions-policy",),
    "collaboration_policy_follow_up_status": ("--collaboration-policy-follow-up-status",),
    "vscode_title": ("--vscode-title",),
    "package_name": ("--package-name",),
    "package_description": ("--package-description",),
    "package_author": ("--package-author",),
    "package_version": ("--package-version",),
    "package_keywords": ("--package-keyword",),
    "dry_run": ("--dry-run",),
    "scan_mode": ("--scan-mode",),
    "manifest": ("--manifest",),
    "marker": ("--marker",),
    "retained_modules": ("--retained-module",),
    "retained_modules_csv": ("--retained-modules",),
    "local_overrides_file": ("--local-overrides-file",),
    "placeholder_waivers_file": ("--placeholder-waivers-file",),
    "template_only_delete_paths": ("--template-only-delete-path",),
    "azure_devops_organization": ("--azure-devops-organization",),
    "azure_devops_organization_url": ("--azure-devops-organization-url",),
    "azure_devops_project": ("--azure-devops-project",),
    "azure_devops_project_url": ("--azure-devops-project-url",),
    "azure_devops_repository": ("--azure-devops-repository",),
    "azure_devops_repository_url": ("--azure-devops-repository-url",),
    "azure_devops_clone_url": ("--azure-devops-clone-url",),
    "azure_devops_default_branch": ("--azure-devops-default-branch",),
    "azure_boards_policy": ("--azure-boards-policy",),
    "azure_repos_pr_template_policy": ("--azure-repos-pr-template-policy",),
    "azure_branch_policy_reviewer_guidance": ("--azure-branch-policy-reviewer-guidance",),
    "azure_security_intake_policy": ("--azure-security-intake-policy",),
    "azure_security_product_enablement": ("--azure-security-product-enablement",),
    "azure_dependency_update_policy": ("--azure-dependency-update-policy",),
}
SCAN_CLI_FLAGS = {
    "repo_root": ("--repo-root",),
    "repository": ("--repository",),
    "scan_mode": ("--scan-mode",),
    "manifest": ("--manifest",),
    "marker": ("--marker",),
    "retained_modules": ("--retained-module",),
    "retained_modules_csv": ("--retained-modules",),
    "local_overrides_file": ("--local-overrides-file",),
    "placeholder_waivers_file": ("--placeholder-waivers-file",),
    "template_only_delete_paths": ("--template-only-delete-path",),
}
SKIPPED_DISCOVERY_DIRS = {
    ".git",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    "build",
    "dist",
    "node_modules",
    "__pycache__",
}
# Structural validation only; does not enforce GitHub's user/org/repo naming
# rules. Callers must supply a real GitHub identifier.
REPOSITORY_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
HOST_PATTERN = re.compile(r"^[A-Za-z0-9.-]+(?::[0-9]+)?$")
OWNER_REPO_NON_PATH_SEGMENT_PATTERN = re.compile(r"(?<!/)OWNER/REPO(?![A-Za-z0-9_-])")
URL_BOUNDARY_PATTERN = r"(?=$|[^A-Za-z0-9._~:/?#@!$&'*+,;=%-])"
INVALID_PERCENT_ENCODING_PATTERN = re.compile(r"%(?![0-9A-Fa-f]{2})")


@dataclass(frozen=True)
class AzureDevOpsContext:
    """Concrete Azure DevOps Services values used during substitution."""

    organization: str
    organization_url: str
    project: str
    project_url: str
    repository: str
    repository_web_url: str
    clone_url: str
    default_branch: str
    boards_policy: str
    pr_template_policy: str
    branch_policy_reviewer_guidance: str
    security_intake_policy: str
    security_product_enablement: str
    dependency_update_policy: str


@dataclass(frozen=True)
class ReplacementContext:
    """Concrete downstream values used during placeholder substitution."""

    host_provider: str
    repository: str | None
    github_host: str
    azure_devops: AzureDevOpsContext | None
    codeowners_owner: str | None
    conduct_contact: str | None
    conduct_contact_sentence: str | None
    security_contact: str | None
    security_contact_section: str | None
    security_reporting_mode: str | None
    security_reporting_mode_selected: bool
    issue_label_policy: str | None
    issue_labels: tuple[str, ...] | None
    discussions_policy: str | None
    collaboration_policy_follow_up_status: str | None
    vscode_title: str | None
    package_name: str | None
    package_description: str | None
    package_author: str | None
    package_version: str | None
    package_keywords: tuple[str, ...] | None

    @property
    def has_explicit_reporting_selection(self) -> bool:
        """Distinguish a selected reporting policy from legacy token substitution."""
        return (
            self.security_reporting_mode_selected or self.host_provider == "azure-devops-services"
        )

    @property
    def security_todo_replacement(self) -> str | None:
        """Return the security-contact TODO replacement, or None when no security decision was made.

        Returns None when the run supplied no security inputs at all (no reporting
        mode, security contact, or contact section), so the SECURITY.md TODO marker is
        left intact instead of being rewritten as an intentional omission for a run --
        such as a repository-less or package-metadata-only run -- that made no security
        decision. The marker is only rewritten when the run actually configures a
        security contact or selects a reporting mode that intentionally omits one.
        """
        if (
            self.security_contact is None
            and self.security_contact_section is None
            and self.security_reporting_mode is None
        ):
            return None
        if self.security_contact is None and self.security_contact_section is None:
            return "<!-- Security contact intentionally omitted by reporting mode -->"
        return "<!-- Security contact configured -->"

    @property
    def has_package_metadata(self) -> bool:
        """Return whether package metadata replacement was requested."""
        return any(
            value is not None
            for value in (
                self.package_name,
                self.package_description,
                self.package_author,
                self.package_version,
                self.package_keywords,
            )
        )

    @property
    def has_collaboration_policy(self) -> bool:
        """Return whether issue/PR collaboration policy rendering was requested."""
        return self.issue_label_policy is not None or self.discussions_policy is not None

    @property
    def uses_github_surfaces(self) -> bool:
        """Return whether GitHub-specific repository surfaces are in scope."""
        return self.host_provider in GITHUB_HOST_PROVIDERS


@dataclass(frozen=True)
class ReplacementRule:
    """One exact placeholder or approved URL replacement rule."""

    name: str
    placeholder: str
    replacement: str
    paths: tuple[str, ...]
    replace: Callable[[str], tuple[str, int]]


@dataclass(frozen=True)
class ReplacementRecord:
    """A replacement performed in one file."""

    path: str
    rule_name: str
    count: int


@dataclass(frozen=True)
class ScanFinding:
    """An unresolved placeholder or corruption pattern found after substitution."""

    kind: str
    path: str
    line_number: int
    matched_text: str
    message: str
    token_name: str | None = None
    manifest_relation: str | None = None
    failure_disposition: str = DISPOSITION_RETAINED_HARD_FAILURE
    context: str = CONTEXT_RETAINED_PATH
    waiver_state: str = WAIVER_STATE_NOT_APPLICABLE

    def format_message(self) -> str:
        """Return a human-readable finding message."""
        details = [self.message]
        if self.token_name is not None:
            details.append(f"token={self.token_name}")
        if self.manifest_relation is not None:
            details.append(f"relation={self.manifest_relation}")
        details.append(f"context={self.context}")
        details.append(f"disposition={self.failure_disposition}")
        details.append(f"waiver={self.waiver_state}")
        return (
            f"{self.path}:{self.line_number}: {self.kind}: "
            f"{self.matched_text} ({'; '.join(details)})"
        )


def parse_repository(repository: str) -> tuple[str, str]:
    """Validate the structural shape of an ``OWNER/REPO`` identifier and split it.

    Performs character-class validation only; does not enforce GitHub's
    actual user, organization, or repository naming rules. Callers must
    supply a real GitHub identifier.
    """
    if not REPOSITORY_PATTERN.fullmatch(repository):
        raise PlaceholderError(
            "Repository must use the OWNER/REPO form with URL-safe characters "
            "(letters, digits, underscore, dot, hyphen) in each segment. The "
            "helper performs structural validation only; the caller is "
            "responsible for ensuring the value matches a real GitHub identifier."
        )
    owner, repo = repository.split("/", 1)
    return owner, repo


def validate_github_host(github_host: str) -> str:
    """Validate a GitHub host override without accepting schemes or paths."""
    if not HOST_PATTERN.fullmatch(github_host):
        raise PlaceholderError(
            "GitHub host must be a host name, optionally with a port, and must not "
            "include a URL scheme or path."
        )
    return github_host


def validate_codeowners_owner(codeowners_owner: str) -> str:
    """Validate a CODEOWNERS owner placeholder replacement."""
    if not codeowners_owner.startswith("@") or any(
        character.isspace() for character in codeowners_owner
    ):
        raise PlaceholderError(
            "CODEOWNERS owner must start with @ and must not contain whitespace."
        )
    return codeowners_owner


def validate_non_empty(value: str, field_name: str) -> str:
    """Validate a required non-empty CLI value."""
    if not value.strip():
        raise PlaceholderError(f"{field_name} must not be empty.")
    return value


def validate_optional_non_empty(value: str | None, field_name: str) -> str | None:
    """Validate an optional non-empty CLI value."""
    if value is None:
        return None
    return validate_non_empty(value, field_name)


def validate_single_line_non_empty(value: str, field_name: str) -> str:
    """Validate a required non-empty CLI value that must fit on one line."""
    validated = validate_non_empty(value, field_name)
    if "\n" in validated or "\r" in validated:
        raise PlaceholderError(f"{field_name} must be a single-line value.")
    return validated


def validate_choice(value: str, field_name: str, choices: Sequence[str]) -> str:
    """Validate a CLI enum value against an explicit list of choices."""
    if value not in choices:
        quoted_choices = ", ".join(choices)
        raise PlaceholderError(f"{field_name} must be one of: {quoted_choices}.")
    return value


def validate_host_provider(host_provider: str) -> str:
    """Validate a host-provider mode name."""
    return validate_choice(host_provider, "--host-provider", HOST_PROVIDERS)


def validate_azure_devops_segment(value: str, field_name: str) -> str:
    """Validate an Azure DevOps path segment before URL generation."""
    validated = validate_single_line_non_empty(value, field_name)
    if validated != validated.strip():
        raise PlaceholderError(f"{field_name} must not include leading or trailing whitespace.")
    if "/" in validated or "\\" in validated:
        raise PlaceholderError(f"{field_name} must be one Azure DevOps path segment.")
    if any(ord(character) < 32 for character in validated):
        raise PlaceholderError(f"{field_name} must not contain control characters.")
    return validated


def quote_azure_devops_segment(value: str) -> str:
    """Percent-encode one Azure DevOps URL path segment."""
    return quote(value, safe="")


def validate_azure_devops_url(raw_url: str, field_name: str) -> SplitResult:
    """Parse and validate a credential-free Azure DevOps Services URL."""
    url = validate_single_line_non_empty(raw_url, field_name)
    if re.search(r"\s", url):
        raise PlaceholderError(
            f"{field_name} must not contain whitespace; percent-encode spaces as %20."
        )
    if INVALID_PERCENT_ENCODING_PATTERN.search(url):
        raise PlaceholderError(f"{field_name} contains malformed percent encoding.")
    parts = urlsplit(url)
    if parts.scheme.lower() != "https":
        raise PlaceholderError(f"{field_name} must use https.")
    if not parts.netloc or parts.hostname is None:
        raise PlaceholderError(f"{field_name} must include a host.")
    try:
        _port = parts.port
    except ValueError as error:
        raise PlaceholderError(f"{field_name} contains an invalid port.") from error
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise PlaceholderError(f"{field_name} must not contain embedded credentials.")
    if parts.query or parts.fragment:
        raise PlaceholderError(f"{field_name} must not include a query string or fragment.")
    return parts


def azure_devops_host_kind(parts: SplitResult, field_name: str) -> str:
    """Return the recognized Azure DevOps Services host shape."""
    hostname = parts.hostname
    if hostname is None:
        raise PlaceholderError(f"{field_name} must include a host.")
    hostname = hostname.lower()
    if hostname == "dev.azure.com":
        return "dev.azure.com"
    if hostname.endswith(".visualstudio.com") and hostname != "visualstudio.com":
        return "visualstudio.com"
    raise PlaceholderError(
        f"{field_name} must use https://dev.azure.com/<organization> or "
        "https://<organization>.visualstudio.com."
    )


def azure_devops_path_segments(parts: SplitResult, field_name: str) -> tuple[str, ...]:
    """Return decoded Azure DevOps URL path segments after structural validation."""
    path = parts.path.strip("/")
    if not path:
        return ()
    segments = tuple(path.split("/"))
    if any(segment == "" for segment in segments):
        raise PlaceholderError(f"{field_name} must not include empty path segments.")
    return tuple(unquote(segment) for segment in segments)


def normalize_azure_devops_url(parts: SplitResult) -> str:
    """Return an Azure DevOps URL without query, fragment, or trailing slash."""
    normalized_path = parts.path.rstrip("/")
    return urlunsplit(("https", parts.netloc, normalized_path, "", ""))


def validate_azure_devops_organization_url(raw_url: str, organization: str) -> str:
    """Validate an Azure DevOps Services organization URL."""
    parts = validate_azure_devops_url(raw_url, "--azure-devops-organization-url")
    host_kind = azure_devops_host_kind(parts, "--azure-devops-organization-url")
    segments = azure_devops_path_segments(parts, "--azure-devops-organization-url")
    if host_kind == "dev.azure.com":
        if len(segments) != 1 or segments[0].casefold() != organization.casefold():
            raise PlaceholderError(
                "--azure-devops-organization-url must use the selected organization "
                "as its only path segment."
            )
    else:
        hostname = parts.hostname
        if hostname is None:
            raise PlaceholderError("--azure-devops-organization-url must include a host.")
        account_name = hostname[: -len(".visualstudio.com")]
        if segments or account_name.casefold() != organization.casefold():
            raise PlaceholderError(
                "--azure-devops-organization-url must use the selected organization "
                "as the visualstudio.com account name and must not include a path."
            )
    return normalize_azure_devops_url(parts)


def validate_azure_devops_project_url(
    raw_url: str,
    *,
    organization: str,
    project: str,
) -> str:
    """Validate an Azure DevOps Services project URL override."""
    parts = validate_azure_devops_url(raw_url, "--azure-devops-project-url")
    host_kind = azure_devops_host_kind(parts, "--azure-devops-project-url")
    segments = azure_devops_path_segments(parts, "--azure-devops-project-url")
    if host_kind == "dev.azure.com":
        if len(segments) != 2 or (
            segments[0].casefold() != organization.casefold() or segments[1] != project
        ):
            raise PlaceholderError(
                "--azure-devops-project-url must use the selected organization and project path."
            )
    else:
        hostname = parts.hostname
        if hostname is None:
            raise PlaceholderError("--azure-devops-project-url must include a host.")
        account_name = hostname[: -len(".visualstudio.com")]
        if (
            len(segments) != 1
            or account_name.casefold() != organization.casefold()
            or segments[0] != project
        ):
            raise PlaceholderError(
                "--azure-devops-project-url must use the selected organization "
                "account and project path."
            )
    return normalize_azure_devops_url(parts)


def validate_azure_devops_repository_url(
    raw_url: str,
    *,
    organization: str,
    project: str,
    repository: str,
    field_name: str,
) -> str:
    """Validate an Azure Repos repository or clone URL override."""
    parts = validate_azure_devops_url(raw_url, field_name)
    host_kind = azure_devops_host_kind(parts, field_name)
    segments = azure_devops_path_segments(parts, field_name)
    if host_kind == "dev.azure.com":
        expected = (organization, project, "_git", repository)
        if len(segments) != 4 or (
            segments[0].casefold() != expected[0].casefold() or segments[1:] != expected[1:]
        ):
            raise PlaceholderError(
                f"{field_name} must use the selected organization, project, "
                "and repository under /_git/."
            )
    else:
        hostname = parts.hostname
        if hostname is None:
            raise PlaceholderError(f"{field_name} must include a host.")
        account_name = hostname[: -len(".visualstudio.com")]
        if (
            len(segments) != 3
            or account_name.casefold() != organization.casefold()
            or segments != (project, "_git", repository)
        ):
            raise PlaceholderError(
                f"{field_name} must use the selected organization account, project, "
                "and repository under /_git/."
            )
    return normalize_azure_devops_url(parts)


def build_azure_devops_url(base_url: str, *segments: str) -> str:
    """Build an Azure DevOps Services URL from a validated base and path segments."""
    encoded_segments = "/".join(quote_azure_devops_segment(segment) for segment in segments)
    return f"{base_url.rstrip('/')}/{encoded_segments}"


def validate_azure_policy(
    value: str | None,
    *,
    field_name: str,
    default: str,
    choices: Sequence[str],
) -> str:
    """Validate or default one Azure DevOps policy selector."""
    return default if value is None else validate_choice(value, field_name, choices)


def azure_devops_inputs_supplied(values: dict[str, str | None]) -> bool:
    """Return whether any Azure DevOps provider value was supplied."""
    return any(value is not None for value in values.values())


def github_only_inputs_supplied(
    *,
    repository: str | None,
    github_host: str,
    codeowners_owner: str | None,
    issue_label_policy: str | None,
    issue_labels: Sequence[str] | None,
    discussions_policy: str | None,
) -> bool:
    """Return whether GitHub-specific replacement inputs were supplied."""
    return (
        repository is not None
        or github_host != "github.com"
        or codeowners_owner is not None
        or issue_label_policy is not None
        or issue_labels is not None
        or discussions_policy is not None
    )


def resolve_host_provider(
    host_provider: str | None,
    *,
    azure_inputs: dict[str, str | None],
    repository: str | None,
    github_host: str,
    codeowners_owner: str | None,
    issue_label_policy: str | None,
    issue_labels: Sequence[str] | None,
    discussions_policy: str | None,
) -> str:
    """Resolve the host-provider mode while preserving backward compatibility."""
    if host_provider is not None:
        return validate_host_provider(host_provider)
    if azure_devops_inputs_supplied(azure_inputs):
        if github_only_inputs_supplied(
            repository=repository,
            github_host=github_host,
            codeowners_owner=codeowners_owner,
            issue_label_policy=issue_label_policy,
            issue_labels=issue_labels,
            discussions_policy=discussions_policy,
        ):
            raise PlaceholderError(
                "Azure DevOps and GitHub-specific inputs were both supplied; "
                "set --host-provider dual when both hosts are intentional."
            )
        return "azure-devops-services"
    return "github"


def validate_provider_inputs(
    *,
    host_provider: str,
    azure_inputs: dict[str, str | None],
    repository: str | None,
    github_host: str,
    codeowners_owner: str | None,
    issue_label_policy: str | None,
    issue_labels: Sequence[str] | None,
    discussions_policy: str | None,
    security_reporting_mode: str | None,
) -> None:
    """Reject host-provider combinations that would render incompatible surfaces."""
    if host_provider in {"github", "github-enterprise-server"} and azure_devops_inputs_supplied(
        azure_inputs
    ):
        raise PlaceholderError(
            "Azure DevOps provider fields require --host-provider azure-devops-services "
            "or --host-provider dual."
        )
    if host_provider == "dual" and repository is None:
        raise PlaceholderError("--host-provider dual requires --repository for GitHub surfaces.")
    if host_provider != "azure-devops-services":
        return

    incompatible_inputs: list[str] = []
    if repository is not None:
        incompatible_inputs.append("--repository")
    if github_host != "github.com":
        incompatible_inputs.append("--github-host")
    if codeowners_owner is not None:
        incompatible_inputs.append("--codeowners-owner")
    if issue_label_policy is not None or issue_labels is not None:
        incompatible_inputs.append("--issue-label-policy/--issue-label")
    if discussions_policy is not None:
        incompatible_inputs.append("--discussions-policy")
    if security_reporting_mode is not None:
        # SECURITY.md rendering for Azure-only adoptions is driven by
        # --azure-security-intake-policy/--security-contact, so any
        # --security-reporting-mode value (including contact-only) is a no-op here.
        incompatible_inputs.append("--security-reporting-mode")
    if incompatible_inputs:
        raise PlaceholderError(
            "--host-provider azure-devops-services cannot be combined with "
            "GitHub-specific inputs: "
            + ", ".join(incompatible_inputs)
            + ". Use --host-provider dual when both hosts are intentional."
        )


def build_azure_devops_context(
    *,
    host_provider: str,
    azure_devops_organization: str | None,
    azure_devops_organization_url: str | None,
    azure_devops_project: str | None,
    azure_devops_project_url: str | None,
    azure_devops_repository: str | None,
    azure_devops_repository_url: str | None,
    azure_devops_clone_url: str | None,
    azure_devops_default_branch: str | None,
    azure_boards_policy: str | None,
    azure_repos_pr_template_policy: str | None,
    azure_branch_policy_reviewer_guidance: str | None,
    azure_security_intake_policy: str | None,
    azure_security_product_enablement: str | None,
    azure_dependency_update_policy: str | None,
    security_contact: str | None,
    security_contact_section: str | None,
) -> AzureDevOpsContext | None:
    """Build validated Azure DevOps Services context when the provider requires it."""
    if host_provider not in AZURE_DEVOPS_HOST_PROVIDERS:
        return None
    if azure_devops_organization is None:
        raise PlaceholderError(
            "--azure-devops-organization is required for Azure DevOps Services adoption."
        )
    if azure_devops_project is None:
        raise PlaceholderError("--azure-devops-project is required for Azure DevOps adoption.")
    if azure_devops_repository is None:
        raise PlaceholderError("--azure-devops-repository is required for Azure Repos adoption.")

    organization = validate_azure_devops_segment(
        azure_devops_organization,
        "--azure-devops-organization",
    )
    project = validate_azure_devops_segment(azure_devops_project, "--azure-devops-project")
    repository = validate_azure_devops_segment(
        azure_devops_repository,
        "--azure-devops-repository",
    )
    organization_url = (
        validate_azure_devops_organization_url(azure_devops_organization_url, organization)
        if azure_devops_organization_url is not None
        else build_azure_devops_url("https://dev.azure.com", organization)
    )
    project_url = (
        validate_azure_devops_project_url(
            azure_devops_project_url,
            organization=organization,
            project=project,
        )
        if azure_devops_project_url is not None
        else build_azure_devops_url(organization_url, project)
    )
    repository_web_url = (
        validate_azure_devops_repository_url(
            azure_devops_repository_url,
            organization=organization,
            project=project,
            repository=repository,
            field_name="--azure-devops-repository-url",
        )
        if azure_devops_repository_url is not None
        else build_azure_devops_url(organization_url, project, "_git", repository)
    )
    clone_url = (
        validate_azure_devops_repository_url(
            azure_devops_clone_url,
            organization=organization,
            project=project,
            repository=repository,
            field_name="--azure-devops-clone-url",
        )
        if azure_devops_clone_url is not None
        else repository_web_url
    )
    security_intake_default = (
        "security-contact"
        if security_contact is not None or security_contact_section is not None
        else "manual-follow-up"
    )
    security_intake_policy_value = validate_azure_policy(
        azure_security_intake_policy,
        field_name="--azure-security-intake-policy",
        default=security_intake_default,
        choices=AZURE_DEVOPS_SECURITY_INTAKE_POLICIES,
    )
    return AzureDevOpsContext(
        organization=organization,
        organization_url=organization_url,
        project=project,
        project_url=project_url,
        repository=repository,
        repository_web_url=repository_web_url,
        clone_url=clone_url,
        default_branch=validate_single_line_non_empty(
            azure_devops_default_branch or "main",
            "--azure-devops-default-branch",
        ),
        boards_policy=validate_azure_policy(
            azure_boards_policy,
            field_name="--azure-boards-policy",
            default="manual-follow-up",
            choices=AZURE_DEVOPS_BOARDS_POLICIES,
        ),
        pr_template_policy=validate_azure_policy(
            azure_repos_pr_template_policy,
            field_name="--azure-repos-pr-template-policy",
            default="materialize",
            choices=AZURE_DEVOPS_PR_TEMPLATE_POLICIES,
        ),
        branch_policy_reviewer_guidance=validate_azure_policy(
            azure_branch_policy_reviewer_guidance,
            field_name="--azure-branch-policy-reviewer-guidance",
            default="manual-follow-up",
            choices=AZURE_DEVOPS_BRANCH_POLICY_POLICIES,
        ),
        security_intake_policy=security_intake_policy_value,
        security_product_enablement=validate_azure_policy(
            azure_security_product_enablement,
            field_name="--azure-security-product-enablement",
            default="none",
            choices=AZURE_DEVOPS_SECURITY_PRODUCT_POLICIES,
        ),
        dependency_update_policy=validate_azure_policy(
            azure_dependency_update_policy,
            field_name="--azure-dependency-update-policy",
            default="none",
            choices=AZURE_DEVOPS_DEPENDENCY_UPDATE_POLICIES,
        ),
    )


def validate_package_keywords(package_keywords: Sequence[str] | None) -> tuple[str, ...] | None:
    """Validate optional package keyword metadata."""
    if package_keywords is None:
        return None
    validated_keywords = tuple(
        validate_non_empty(keyword, "--package-keyword") for keyword in package_keywords
    )
    if not validated_keywords:
        raise PlaceholderError("--package-keyword must be supplied at least once when present.")
    return validated_keywords


def validate_security_reporting_mode(security_reporting_mode: str) -> str:
    """Validate a security-reporting mode name."""
    if security_reporting_mode not in SECURITY_REPORTING_MODES:
        quoted_modes = ", ".join(SECURITY_REPORTING_MODES)
        raise PlaceholderError(f"--security-reporting-mode must be one of: {quoted_modes}.")
    return security_reporting_mode


def validate_issue_label_policy(issue_label_policy: str) -> str:
    """Validate an issue-label policy name."""
    if issue_label_policy not in ISSUE_LABEL_POLICIES:
        quoted_policies = ", ".join(ISSUE_LABEL_POLICIES)
        raise PlaceholderError(f"--issue-label-policy must be one of: {quoted_policies}.")
    return issue_label_policy


def validate_discussions_policy(discussions_policy: str) -> str:
    """Validate a Discussions contact-link policy name."""
    if discussions_policy not in DISCUSSIONS_POLICIES:
        quoted_policies = ", ".join(DISCUSSIONS_POLICIES)
        raise PlaceholderError(f"--discussions-policy must be one of: {quoted_policies}.")
    return discussions_policy


def validate_issue_labels(issue_labels: Sequence[str] | None) -> tuple[str, ...] | None:
    """Validate optional issue labels for the custom issue-label policy."""
    if issue_labels is None:
        return None
    validated_labels = tuple(validate_non_empty(label, "--issue-label") for label in issue_labels)
    if not validated_labels:
        raise PlaceholderError("--issue-label must be supplied at least once when present.")
    invalid_labels = [label for label in validated_labels if "\n" in label or "\r" in label]
    if invalid_labels:
        raise PlaceholderError("--issue-label values must be single-line labels.")
    return validated_labels


def resolve_issue_label_policy(
    *,
    issue_label_policy: str | None,
    issue_labels: tuple[str, ...] | None,
) -> str | None:
    """Resolve the label policy, inferring custom when labels are supplied."""
    if issue_label_policy is None:
        return "custom" if issue_labels is not None else None
    resolved_policy = validate_issue_label_policy(issue_label_policy)
    if resolved_policy == "custom" and issue_labels is None:
        raise PlaceholderError("--issue-label-policy custom requires at least one --issue-label.")
    if resolved_policy != "custom" and issue_labels is not None:
        raise PlaceholderError("--issue-label can only be used with --issue-label-policy custom.")
    return resolved_policy


def validate_collaboration_policy_follow_up(
    *,
    issue_label_policy: str | None,
    discussions_policy: str | None,
    collaboration_policy_follow_up_status: str | None,
) -> str | None:
    """Validate follow-up status for policies that leave manual setup open."""
    follow_up_status = validate_optional_non_empty(
        collaboration_policy_follow_up_status,
        "--collaboration-policy-follow-up-status",
    )
    needs_follow_up = (
        issue_label_policy in ISSUE_LABEL_FOLLOW_UP_POLICIES
        or discussions_policy in DISCUSSIONS_FOLLOW_UP_POLICIES
    )
    if needs_follow_up and follow_up_status is None:
        raise PlaceholderError(
            "--collaboration-policy-follow-up-status is required when "
            "--issue-label-policy is create-manual-follow-up or "
            "--discussions-policy is deferred-planned-render/deferred-not-rendered; "
            "record the matching _TODO-repo-init.md dependent-file status."
        )
    return follow_up_status


def resolve_security_reporting_mode(
    *,
    security_reporting_mode: str | None,
    security_contact: str | None,
    security_contact_section: str | None,
    require_security_decision: bool,
) -> str:
    """Resolve explicit and backward-compatible security-reporting mode input."""
    if security_reporting_mode is None:
        if not require_security_decision:
            return "both"
        if security_contact is None and security_contact_section is None:
            raise PlaceholderError(
                "Either --security-reporting-mode or --security-contact is required; "
                "--security-contact-section may be used instead of --security-contact."
            )
        return "both"
    return validate_security_reporting_mode(security_reporting_mode)


def resolve_repo_root(raw_repo_root: str | None) -> Path:
    """Resolve the repository root used for replacement and scanning."""
    repo_root = Path(raw_repo_root).expanduser() if raw_repo_root else REPO_ROOT
    resolved = repo_root.resolve()
    if not resolved.is_dir():
        raise PlaceholderError("Repository root does not exist or is not a directory.")
    return resolved


def resolve_repo_path(repo_root: Path, relative_path: str) -> Path:
    """Resolve a committed relative path inside ``repo_root`` without following symlinks."""
    if "\\" in relative_path or Path(relative_path).is_absolute():
        raise PlaceholderError(f"Allowlisted path must be repository-relative: {relative_path}")
    candidate = repo_root / relative_path
    current = repo_root
    for part in Path(relative_path).parts:
        current = current / part
        if current.is_symlink():
            raise PlaceholderError(f"Allowlisted path must not traverse a symlink: {relative_path}")
    resolved = candidate.resolve()
    try:
        resolved.relative_to(repo_root)
    except ValueError as error:
        raise PlaceholderError(
            f"Allowlisted path escapes repository root: {relative_path}"
        ) from error
    return resolved


def read_text(path: Path, display_path: str) -> str:
    """Read UTF-8 text without newline translation."""
    try:
        return path.read_bytes().decode("utf-8")
    except UnicodeDecodeError as error:
        raise PlaceholderError(f"{display_path}: file is not valid UTF-8.") from error
    except OSError as error:
        error_summary = f"{type(error).__name__}: {error.strerror or 'I/O error'}"
        raise PlaceholderError(f"{display_path}: unable to read file ({error_summary}).") from error


def write_text(path: Path, display_path: str, text: str) -> None:
    """Write UTF-8 text without newline translation."""
    try:
        path.write_bytes(text.encode("utf-8"))
    except OSError as error:
        error_summary = f"{type(error).__name__}: {error.strerror or 'I/O error'}"
        raise PlaceholderError(
            f"{display_path}: unable to write file ({error_summary})."
        ) from error


def replace_literal(placeholder: str, replacement: str) -> Callable[[str], tuple[str, int]]:
    """Build an exact literal replacement callable."""

    def replace(text: str) -> tuple[str, int]:
        count = text.count(placeholder)
        return text.replace(placeholder, replacement), count

    return replace


def replace_owner_repo_token(repository: str) -> Callable[[str], tuple[str, int]]:
    """Build the non-URL ``OWNER/REPO`` token replacement callable."""

    def replace(text: str) -> tuple[str, int]:
        return OWNER_REPO_NON_PATH_SEGMENT_PATTERN.subn(repository, text)

    return replace


def replace_url_pattern(placeholder: str, replacement: str) -> Callable[[str], tuple[str, int]]:
    """Build a URL replacement callable that requires a URL boundary after the placeholder."""
    pattern = re.compile(re.escape(placeholder) + URL_BOUNDARY_PATTERN)

    def replace(text: str) -> tuple[str, int]:
        return pattern.subn(lambda _match: replacement, text)

    return replace


def build_replacement_context(
    host_provider: str | None = None,
    repository: str | None = None,
    github_host: str = "github.com",
    azure_devops_organization: str | None = None,
    azure_devops_organization_url: str | None = None,
    azure_devops_project: str | None = None,
    azure_devops_project_url: str | None = None,
    azure_devops_repository: str | None = None,
    azure_devops_repository_url: str | None = None,
    azure_devops_clone_url: str | None = None,
    azure_devops_default_branch: str | None = None,
    azure_boards_policy: str | None = None,
    azure_repos_pr_template_policy: str | None = None,
    azure_branch_policy_reviewer_guidance: str | None = None,
    azure_security_intake_policy: str | None = None,
    azure_security_product_enablement: str | None = None,
    azure_dependency_update_policy: str | None = None,
    codeowners_owner: str | None = None,
    conduct_contact: str | None = None,
    conduct_contact_sentence: str | None = None,
    security_contact: str | None = None,
    security_contact_section: str | None = None,
    security_reporting_mode: str | None = None,
    issue_label_policy: str | None = None,
    issue_labels: Sequence[str] | None = None,
    discussions_policy: str | None = None,
    collaboration_policy_follow_up_status: str | None = None,
    vscode_title: str | None = None,
    package_name: str | None = None,
    package_description: str | None = None,
    package_author: str | None = None,
    package_version: str | None = None,
    package_keywords: Sequence[str] | None = None,
) -> ReplacementContext:
    """Return validated replacement values for the helper."""
    owner: str | None = None
    repo: str | None = None
    if repository is not None:
        owner, repo = parse_repository(repository)
    azure_inputs = {
        "azure_devops_organization": azure_devops_organization,
        "azure_devops_organization_url": azure_devops_organization_url,
        "azure_devops_project": azure_devops_project,
        "azure_devops_project_url": azure_devops_project_url,
        "azure_devops_repository": azure_devops_repository,
        "azure_devops_repository_url": azure_devops_repository_url,
        "azure_devops_clone_url": azure_devops_clone_url,
        "azure_devops_default_branch": azure_devops_default_branch,
        "azure_boards_policy": azure_boards_policy,
        "azure_repos_pr_template_policy": azure_repos_pr_template_policy,
        "azure_branch_policy_reviewer_guidance": azure_branch_policy_reviewer_guidance,
        "azure_security_intake_policy": azure_security_intake_policy,
        "azure_security_product_enablement": azure_security_product_enablement,
        "azure_dependency_update_policy": azure_dependency_update_policy,
    }
    resolved_host_provider = resolve_host_provider(
        host_provider,
        azure_inputs=azure_inputs,
        repository=repository,
        github_host=github_host,
        codeowners_owner=codeowners_owner,
        issue_label_policy=issue_label_policy,
        issue_labels=issue_labels,
        discussions_policy=discussions_policy,
    )
    validate_provider_inputs(
        host_provider=resolved_host_provider,
        azure_inputs=azure_inputs,
        repository=repository,
        github_host=github_host,
        codeowners_owner=codeowners_owner,
        issue_label_policy=issue_label_policy,
        issue_labels=issue_labels,
        discussions_policy=discussions_policy,
        security_reporting_mode=security_reporting_mode,
    )
    validated_security_contact = (
        validate_non_empty(security_contact, "--security-contact")
        if security_contact is not None
        else None
    )
    validated_security_contact_section = validate_optional_non_empty(
        security_contact_section,
        "--security-contact-section",
    )
    azure_context = build_azure_devops_context(
        host_provider=resolved_host_provider,
        azure_devops_organization=azure_devops_organization,
        azure_devops_organization_url=azure_devops_organization_url,
        azure_devops_project=azure_devops_project,
        azure_devops_project_url=azure_devops_project_url,
        azure_devops_repository=azure_devops_repository,
        azure_devops_repository_url=azure_devops_repository_url,
        azure_devops_clone_url=azure_devops_clone_url,
        azure_devops_default_branch=azure_devops_default_branch,
        azure_boards_policy=azure_boards_policy,
        azure_repos_pr_template_policy=azure_repos_pr_template_policy,
        azure_branch_policy_reviewer_guidance=azure_branch_policy_reviewer_guidance,
        azure_security_intake_policy=azure_security_intake_policy,
        azure_security_product_enablement=azure_security_product_enablement,
        azure_dependency_update_policy=azure_dependency_update_policy,
        security_contact=validated_security_contact,
        security_contact_section=validated_security_contact_section,
    )
    require_security_decision = repository is not None
    resolved_security_reporting_mode: str | None = resolve_security_reporting_mode(
        security_reporting_mode=security_reporting_mode,
        security_contact=validated_security_contact,
        security_contact_section=validated_security_contact_section,
        require_security_decision=require_security_decision,
    )
    if not require_security_decision and security_reporting_mode is None:
        has_security_contact_override = (
            validated_security_contact is not None or validated_security_contact_section is not None
        )
        if has_security_contact_override and azure_context is None:
            raise PlaceholderError(
                "--security-contact and --security-contact-section configure the "
                "SECURITY.md reporting section, which is only rendered when a "
                "reporting mode is selected. Supply --repository, or set "
                "--security-reporting-mode explicitly (for example, "
                "--security-reporting-mode contact-only), so the override is "
                "applied instead of silently ignored; use --conduct-contact to set "
                "the Code of Conduct contact independently."
            )
        resolved_security_reporting_mode = None
    if (
        resolved_security_reporting_mode in SECURITY_CONTACT_REQUIRED_MODES
        and validated_security_contact is None
        and validated_security_contact_section is None
    ):
        raise PlaceholderError(
            "--security-contact or --security-contact-section is required when "
            f"--security-reporting-mode is {resolved_security_reporting_mode}."
        )
    validated_issue_labels = validate_issue_labels(issue_labels)
    resolved_issue_label_policy = resolve_issue_label_policy(
        issue_label_policy=issue_label_policy,
        issue_labels=validated_issue_labels,
    )
    resolved_discussions_policy = (
        validate_discussions_policy(discussions_policy) if discussions_policy is not None else None
    )
    validated_follow_up_status = validate_collaboration_policy_follow_up(
        issue_label_policy=resolved_issue_label_policy,
        discussions_policy=resolved_discussions_policy,
        collaboration_policy_follow_up_status=collaboration_policy_follow_up_status,
    )
    validated_conduct_contact = (
        validate_non_empty(conduct_contact, "--conduct-contact")
        if conduct_contact is not None
        else validated_security_contact if conduct_contact_sentence is None else None
    )
    validated_conduct_contact_sentence = validate_optional_non_empty(
        conduct_contact_sentence,
        "--conduct-contact-sentence",
    )
    return ReplacementContext(
        host_provider=resolved_host_provider,
        repository=repository,
        github_host=validate_github_host(github_host),
        azure_devops=azure_context,
        codeowners_owner=(
            validate_codeowners_owner(codeowners_owner)
            if codeowners_owner is not None
            else validate_codeowners_owner(f"@{owner}") if owner is not None else None
        ),
        conduct_contact=validated_conduct_contact,
        conduct_contact_sentence=validated_conduct_contact_sentence,
        security_contact=validated_security_contact,
        security_contact_section=validated_security_contact_section,
        security_reporting_mode=resolved_security_reporting_mode,
        security_reporting_mode_selected=security_reporting_mode is not None,
        issue_label_policy=resolved_issue_label_policy,
        issue_labels=validated_issue_labels,
        discussions_policy=resolved_discussions_policy,
        collaboration_policy_follow_up_status=validated_follow_up_status,
        vscode_title=(
            validate_non_empty(vscode_title, "--vscode-title")
            if vscode_title is not None
            else validate_non_empty(repo, "--vscode-title") if repo is not None else None
        ),
        package_name=validate_optional_non_empty(package_name, "--package-name"),
        package_description=validate_optional_non_empty(
            package_description,
            "--package-description",
        ),
        package_author=validate_optional_non_empty(package_author, "--package-author"),
        package_version=validate_optional_non_empty(package_version, "--package-version"),
        package_keywords=validate_package_keywords(package_keywords),
    )


def azure_security_contact_section(context: ReplacementContext, *, default_heading: str) -> str:
    """Return an Azure-oriented SECURITY.md private contact section."""
    if context.security_contact_section is not None:
        return context.security_contact_section.rstrip("\n") + "\n"
    if context.security_contact is not None:
        return (
            f"{default_heading}\n\n"
            "Contact the maintainers directly at:\n\n"
            f"- Contact: {context.security_contact}\n"
        )
    return (
        f"{default_heading}\n\n"
        "Maintainers must publish the private security intake route before relying on "
        "this policy.\n"
    )


def azure_security_product_note(azure_context: AzureDevOpsContext) -> str:
    """Return optional Azure DevOps Services security-product setup guidance."""
    notes = {
        "none": "",
        "github-advanced-security": (
            "Maintainers should enable and review GitHub Advanced Security for "
            "Azure DevOps Services before treating service-side scanning as complete."
        ),
        "github-secret-protection": (
            "Maintainers should enable and review GitHub Secret Protection for the "
            "Azure Repos project before treating secret scanning as complete."
        ),
        "github-code-security": (
            "Maintainers should enable and review GitHub Code Security for the Azure "
            "Repos project before treating code scanning as complete."
        ),
        "github-secret-protection-and-code-security": (
            "Maintainers should enable and review GitHub Secret Protection and GitHub "
            "Code Security for the Azure Repos project before treating security "
            "scanning as complete."
        ),
    }
    note = notes[azure_context.security_product_enablement]
    return f"\n{note}\n" if note else ""


AZURE_SECURITY_REPORTING_WARNING = (
    "**Please do NOT report security vulnerabilities through public Azure Boards "
    "work items, Azure Repos pull request comments, or other public project surfaces.**"
)


def build_azure_devops_security_reporting_section(context: ReplacementContext) -> str:
    """Build SECURITY.md reporting guidance for Azure DevOps Services adoption."""
    assert context.azure_devops is not None
    azure_context = context.azure_devops
    if azure_context.security_intake_policy == "security-contact":
        intake_text = (
            "Report vulnerabilities privately using the security contact below.\n\n"
            f"{azure_security_contact_section(context, default_heading='### Security Contact')}"
        )
    elif azure_context.security_intake_policy == "external-process":
        intake_text = (
            "Report vulnerabilities through the maintainers' private external "
            "security intake process. Do not create public Azure Boards work items, "
            "pull request comments, or discussion posts for vulnerabilities.\n"
        )
    elif azure_context.security_intake_policy == "manual-follow-up":
        intake_text = (
            "> **Maintainers:** Finalize the private security intake route before "
            "publishing this repository for broad use. Until that route is ready, "
            "treat vulnerability intake as a first-adoption service setup task.\n"
        )
    else:
        raise AssertionError(
            f"Unhandled Azure security intake policy: {azure_context.security_intake_policy}"
        )
    return (
        f"## Reporting a Vulnerability\n\n"
        f"{AZURE_SECURITY_REPORTING_WARNING}\n\n"
        f"Azure DevOps Services project: "
        f"[{azure_context.project}]({azure_context.project_url})\n\n"
        f"{intake_text}"
        f"{azure_security_product_note(azure_context)}"
    )


CONTRIBUTING_STRATEGY_COMMENT = (
    "<!--\n"
    "TEMPLATE DESIGN DECISION: Placeholder Strategy\n\n"
    "This file uses OWNER/REPO placeholders (not generic <your-repo> syntax) because:\n"
    "- Enables bulk find-and-replace for template adopters (single operation)\n"
    "- CI automation can verify all placeholders are replaced (.github/workflows/check-placeholders.yml)\n"
    "- Results in working, copy-pastable commands after replacement\n"
    "- Consistent with issue templates and other template files\n\n"
    "Alternative considered: Generic angle-bracket syntax like <your-repository-clone-url>\n"
    "Rejected because: Harder to replace in bulk, produces non-working commands,\n"
    "inconsistent with other files that require real values (CI configs, package.json)\n\n"
    "See README.md Template Setup Checklist for adoption instructions.\n"
    "See [OPTIONAL_CONFIGURATIONS.md](https://github.com/franklesniak/copilot-repo-template/"
    "blob/HEAD/OPTIONAL_CONFIGURATIONS.md) for detailed customization guidance.\n"
    "-->"
)


def replace_contributing_placeholder_strategy_comment(
    text: str,
    _context: ReplacementContext,
) -> tuple[str, int]:
    """Remove the shipped GitHub strategy note at the start of Azure-only docs."""
    title = re.match(r"#[ \t]+[^\r\n]+(?:\r?\n){2,}", text)
    start = title.end() if title else 0
    end = match_owned_markdown_rows(text, start, CONTRIBUTING_STRATEGY_COMMENT)
    if end is None:
        return text, 0
    if text.startswith("\r\n", end):
        end += 2
    elif text.startswith("\n", end):
        end += 1
    remaining = text[end:]
    # Removing one apparent copy must not expose another one on the next run.
    duplicate = match_owned_markdown_rows(
        remaining.lstrip("\r\n"), 0, CONTRIBUTING_STRATEGY_COMMENT
    )
    if duplicate is not None:
        return text, 0
    return text[:start] + remaining, 1


def replace_contributing_clone_block(
    text: str,
    context: ReplacementContext,
) -> tuple[str, int]:
    """Render only the shipped clone block, preserving adjacent optional sections."""
    assert context.azure_devops is not None
    template_block = (
        "### 1. Clone the Repository\n\n"
        "<!-- CUSTOMIZE: Replace `OWNER/REPO` with your organization and repository name -->\n\n"
        "```bash\n"
        "git clone https://github.com/OWNER/REPO.git\n"
        "cd REPO\n"
        "```\n"
    )
    # Unknown or ambiguous blocks remain subject to the unresolved-placeholder scan.
    if text.count(template_block) != 1:
        return text, 0
    azure_context = context.azure_devops
    replacement = (
        "### 1. Clone the Repository\n\n"
        "```bash\n"
        f"git clone {azure_context.clone_url}\n"
        f"cd {shlex.quote(azure_context.repository)}\n"
        "```\n"
    )
    return text.replace(template_block, replacement, 1), 1


def replace_contributing_questions_block(
    text: str,
    context: ReplacementContext,
) -> tuple[str, int | None]:
    """Render owned issue-intake guidance, with None for a missing live heading."""
    assert context.azure_devops is not None
    lines = _physical_lines(text)
    candidates = [
        row for row, line in enumerate(lines, 1) if line == CONTRIBUTING_QUESTIONS_HEADING
    ]
    if not candidates:
        return text, None
    try:
        readings = [
            _read_headings(lines[: candidates[-1]], reading, top_level_only=True)
            for reading in _READINGS
        ]
    except UncertainMarkdown as error:
        raise PlaceholderError(
            f"CONTRIBUTING.md: cannot verify the Questions heading ({error})."
        ) from error
    starts = [row for row in candidates if any((row, 2) in headings for headings in readings)]
    if not starts:
        return text, None
    if len(starts) != 1 or not all((starts[0], 2) in headings for headings in readings):
        raise PlaceholderError("CONTRIBUTING.md: cannot identify one live Questions heading.")

    row = starts[0]
    offsets = [0] + [match.end() for match in re.finditer(r"\r\n|\r|\n", text)]
    start = offsets[row - 1]
    template = CONTRIBUTING_QUESTIONS_HEADING + (
        "\n\nIf you have questions or encounter issues:\n\n"
        "<!-- CUSTOMIZE: Replace `OWNER/REPO` with your organization and repository name -->\n\n"
        "1. Check existing [Issues](https://github.com/OWNER/REPO/issues).\n"
        "2. Review the retained documentation in `.github/instructions/`.\n"
        "3. Open a new issue with a clear description of the problem.\n"
    )
    azure_context = context.azure_devops
    azure_prefix = CONTRIBUTING_QUESTIONS_HEADING + (
        "\n\nIf you have questions or encounter issues:\n\n"
        f"1. Review the Azure DevOps Services project: "
        f"[{azure_context.project}]({azure_context.project_url}).\n"
        "2. Review the retained documentation in `.github/instructions/`.\n"
        "3. Follow the Azure Boards intake policy: "
    )
    replacement = f"{azure_prefix}{azure_context.boards_policy}.\n"
    if match_owned_markdown_rows(text, start, replacement) is not None:
        return text, 0
    previous_policies = (f"{azure_prefix}{policy}.\n" for policy in AZURE_DEVOPS_BOARDS_POLICIES)
    for owned in (template, *previous_policies):
        end = match_owned_markdown_rows(text, start, owned)
        if end is not None:
            result, _ = splice_owned_markdown(text, start, end, offsets[row], replacement)
            return result, 1
    raise PlaceholderError(
        "CONTRIBUTING.md: cannot verify owned Questions or Issues? text for Azure rendering. "
        "Update this section manually. To rerun the helper, save any local text and restore "
        "the exact stock section first."
    )


def build_security_reporting_section(context: ReplacementContext) -> str:
    """Build the rendered SECURITY.md reporting section for the selected mode."""
    if context.host_provider == "azure-devops-services":
        return build_azure_devops_security_reporting_section(context)
    if context.security_reporting_mode is None:
        return ""
    direct_url = "https://github.com/OWNER/REPO/security/advisories/new"
    contact_lines = security_contact_section(
        context,
        default_heading="### Security Contact",
    )
    private_lines = (
        f"### GitHub Private Vulnerability Reporting\n\n"
        f"> **Maintainers:** Enable private vulnerability reporting in GitHub settings "
        f"before relying on the direct reporting link: `{direct_url}`.\n\n"
        f"Use GitHub Security Advisories through the "
        f"[private vulnerability reporting form]({direct_url}) after maintainers have "
        f"enabled private vulnerability reporting for this repository.\n"
    )

    if context.security_reporting_mode == "github-private-only":
        return (
            f"## Reporting a Vulnerability\n\n"
            f"**Please do NOT report security vulnerabilities through public GitHub issues.**\n\n"
            f"If you discover a security vulnerability in this project, report it privately "
            f"using GitHub private vulnerability reporting.\n\n"
            f"{private_lines}"
        )
    if context.security_reporting_mode == "contact-only":
        return (
            f"## Reporting a Vulnerability\n\n"
            f"**Please do NOT report security vulnerabilities through public GitHub issues.**\n\n"
            f"If you discover a security vulnerability in this project, report it privately "
            f"using the contact method below.\n\n"
            f"{contact_lines}"
        )
    return (
        f"## Reporting a Vulnerability\n\n"
        f"**Please do NOT report security vulnerabilities through public GitHub issues.**\n\n"
        f"If you discover a security vulnerability in this project, report it privately "
        f"using one of the following methods:\n\n"
        f"### Option 1: GitHub Private Vulnerability Reporting\n\n"
        f"> **Maintainers:** Enable private vulnerability reporting in GitHub settings "
        f"before relying on the direct reporting link: `{direct_url}`.\n\n"
        f"Use GitHub Security Advisories through the "
        f"[private vulnerability reporting form]({direct_url}) after maintainers have "
        f"enabled private vulnerability reporting for this repository. If that form is "
        f"unavailable, use the security contact option below.\n\n"
        f"{security_contact_section(context, default_heading='### Option 2: Security Contact')}"
    )


def security_contact_section(context: ReplacementContext, *, default_heading: str) -> str:
    """Return the SECURITY.md contact section, honoring a whole-section override."""
    if context.security_contact_section is not None:
        return context.security_contact_section.rstrip("\n") + "\n"
    return (
        f"{default_heading}\n\n"
        "Contact the maintainers directly at:\n\n"
        "<!-- TODO: Replace with your security contact email -->\n"
        "<!-- Do not use a users.noreply.github.com address as a security intake channel. -->\n"
        "- Contact: [security contact email]\n"
    )


# Standalone Markdown block reading for ownership of SECURITY.md sections.
class UncertainMarkdown(ValueError):
    """Scanning would require a block rule outside the supported subset."""

    def __init__(self, row: int, reason: str) -> None:
        """Report the original one-based row and the unsupported block rule."""
        super().__init__(f"Markdown row {row}: {reason}")
        self.row = row


_ATX = re.compile(r"#{1,6}(?=[ \t]|\Z)")
_SETEXT = re.compile(r"(?:=+|-+)[ \t]*\Z")
_THEMATIC = re.compile(r"(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})\Z")
_FENCE = re.compile(r"([~]{3,}|[\x60]{3,})(.*)\Z")
_LIST = re.compile(r"(?:[+*-]|[0-9]{1,9}[.)])(?=[ \t]|\Z)")
_REFERENCE = re.compile(r"\[(?:\\.|[^\[\]\\])*(?:\]:|\Z)")
_TABLE_DELIMITER_CHARACTERS = "-:| \t\v\f"
_TABLE_CELL_DELIMITER = re.compile(r":?-+:?\Z")

_BLOCK_NAMES = frozenset("""
    address article aside base basefont blockquote body caption center col colgroup dd
    details dialog dir div dl dt fieldset figcaption figure footer form frame frameset
    h1 h2 h3 h4 h5 h6 head header hr html iframe legend li link main menu menuitem nav
    noframes ol optgroup option p param section summary table tbody td tfoot th thead
    title tr track ul
    """.split())  # noqa: SIM905 - compare tag lists at a glance
_TAG_START = re.compile(r"<(/?)([A-Za-z][A-Za-z0-9-]*)")
_HISTORICAL_RAW_NAMES = frozenset(("pre", "script", "style"))
_RAW_NAMES = _HISTORICAL_RAW_NAMES | {"textarea"}
_RAW_END = re.compile(r"</(?:pre|script|style|textarea)>", re.ASCII | re.IGNORECASE)
_HISTORICAL_RAW_END = re.compile(r"</(?:pre|script|style)>", re.ASCII | re.IGNORECASE)
_ASCII_WHITESPACE = " \t\v\f"
_JAVASCRIPT_WHITESPACE = (
    " \t\v\f\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008"
    "\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
)


def _complete_tag_pattern(
    attribute_space: str, trailing_space: str, unquoted_exclusions: str
) -> re.Pattern[str]:
    # The whitespace at the end of an attribute cannot start another attribute
    # without a name. Possessive runs keep long incomplete tags cheap to reject.
    space = f"[{re.escape(attribute_space)}]"
    trailing = f"[{re.escape(trailing_space)}]"
    name = r"[A-Za-z][A-Za-z0-9-]*+"
    value = rf"""(?:[^{unquoted_exclusions}"'=<>\x60]++|'[^']*+'|"[^"]*+")"""
    attribute = rf"{space}++[A-Za-z_:][A-Za-z0-9:._-]*+(?:{space}*+={space}*+{value})?"
    return re.compile(rf"<(?:/{name}{space}*+|{name}(?:{attribute})*+{space}*+/?)>{trailing}*+\Z")


@dataclass(frozen=True)
class _Reading:
    type_six_extra: str
    allow_lowercase_declaration: bool
    html_whitespace: str
    complete_tag: re.Pattern[str]
    raw_end: re.Pattern[str]
    allow_type_seven_raw_tags: bool = False
    cmark: bool = False
    tables: bool = False


_COMMONMARK = _Reading(
    "search",
    True,
    " \t",
    _complete_tag_pattern(" \t", " \t", r"\x00-\x20\x7f"),
    _RAW_END,
)
_MARKDOWN_IT = _Reading(
    "search",
    True,
    _JAVASCRIPT_WHITESPACE,
    _complete_tag_pattern(_JAVASCRIPT_WHITESPACE, _JAVASCRIPT_WHITESPACE, r"\x00-\x20"),
    _RAW_END,
    allow_type_seven_raw_tags=True,
    tables=True,
)
_CMARK_TAG = _complete_tag_pattern(_ASCII_WHITESPACE, " \t\f", r"\x00 \t\v\f")
_CMARK = _Reading(
    "source",
    False,
    _ASCII_WHITESPACE,
    _CMARK_TAG,
    _RAW_END,
    allow_type_seven_raw_tags=True,
    cmark=True,
    tables=True,
)
# Historical cmark-gfm .3 lacks textarea in both type-1 regexes. A complete
# textarea tag can therefore start its type-7 block, which ends on a blank.
_HISTORICAL_CMARK = _Reading(
    "source",
    False,
    _ASCII_WHITESPACE,
    _CMARK_TAG,
    _HISTORICAL_RAW_END,
    allow_type_seven_raw_tags=True,
    cmark=True,
    tables=True,
)
_READINGS = (_COMMONMARK, _MARKDOWN_IT, _CMARK, _HISTORICAL_CMARK)

_BLANK_LINE_END = re.compile(r"\Z")
_LITERAL_ENDS = (
    ("<!--", re.compile(r"-->")),
    ("<?", re.compile(r"\?>")),
    ("<![CDATA[", re.compile(r"\]\]>")),
)
_DECLARATION_END = re.compile(r">")


def _html_block_end(
    body: str, reading: _Reading, *, paragraph_open: bool, conserve_inline_tags: bool
) -> re.Pattern[str] | None:
    if not body.startswith("<"):
        return None
    for prefix, end in _LITERAL_ENDS:
        if body.startswith(prefix):
            return end
    if body.startswith("<!") and len(body) > 2:
        letter = body[2]
        if "A" <= letter <= "Z" or (reading.allow_lowercase_declaration and "a" <= letter <= "z"):
            return _DECLARATION_END
    tag = _TAG_START.match(body)
    if tag is None:
        return None
    closing, name = tag.groups()
    name = name.lower()
    after_name = body[tag.end() :]
    separated = not after_name or after_name[0] in reading.html_whitespace + ">"
    raw_names = _RAW_NAMES if reading.raw_end is _RAW_END else _HISTORICAL_RAW_NAMES
    if not closing and name in raw_names and separated:
        return reading.raw_end
    if (name in _BLOCK_NAMES or name == reading.type_six_extra) and (
        separated or after_name.startswith("/>")
    ):
        return _BLANK_LINE_END
    if (
        not paragraph_open
        and not conserve_inline_tags
        and (closing or name not in raw_names or reading.allow_type_seven_raw_tags)
        and reading.complete_tag.fullmatch(body)
    ):
        return _BLANK_LINE_END
    return None


def _opening_fence(body: str, reading: _Reading) -> tuple[str, int] | None:
    match = _FENCE.fullmatch(body)
    if match is None:
        return None
    marker, info = match.groups()
    if marker[0] == "\x60" and "\x60" in info:
        return None
    width = min(len(marker), 255) if reading.cmark else len(marker)
    return marker[0], width


def _closes_fence(body: str, fence: tuple[str, int]) -> bool:
    character, width = fence
    marker = body.rstrip(" \t")
    return len(marker) >= width and not marker.strip(character)


def _opening_item(body: str, *, paragraph_open: bool) -> re.Match[str] | None:
    marker = _LIST.match(body)
    if marker is None or not paragraph_open:
        return marker
    if not body[marker.end() :].strip(" \t"):
        return None
    if marker.group(0)[0].isdigit() and int(marker.group(0)[:-1]) != 1:
        return None
    return marker


def _pipe_cells(body: str) -> list[str] | None:
    trimmed = body.rstrip(" \t")
    if not trimmed.startswith("|") or not trimmed.endswith("|") or "\\" in trimmed:
        return None
    return [cell.strip(" \t") for cell in trimmed[1:-1].split("|")]


@dataclass
class _Container:
    marker: str
    margin: int


def _indent(line: str) -> tuple[int, str]:
    body = line.lstrip(" ")
    return len(line) - len(body), body


def _can_continue_without_prefix(
    body: str,
    indent: int,
    reading: _Reading,
    row: int,
    container: _Container,
    *,
    conserve_inline_tags: bool,
) -> bool:
    if not body:
        return False
    if indent >= 4:
        return True
    if _SETEXT.fullmatch(body):
        raise UncertainMarkdown(row, "a Setext underline follows an omitted container prefix")
    item = _LIST.match(body)
    if (
        item is not None
        and not _opening_item(body, paragraph_open=True)
        and container.marker != item.group(0)[-1]
    ):
        raise UncertainMarkdown(row, "an outdented list marker may continue a paragraph")
    html = _html_block_end(
        body, reading, paragraph_open=False, conserve_inline_tags=conserve_inline_tags
    )
    if (
        not reading.cmark
        and html is _BLANK_LINE_END
        and _html_block_end(
            body,
            reading,
            paragraph_open=True,
            conserve_inline_tags=conserve_inline_tags,
        )
        is None
    ):
        raise UncertainMarkdown(row, "an outdented type-7 HTML tag may continue a paragraph")
    return not (
        body.startswith(">")
        or _ATX.match(body)
        or _opening_fence(body, reading)
        or _THEMATIC.fullmatch(body)
        or item
        or html
    )


def _possible_table_delimiter(body: str) -> bool:
    return "-" in body and not body.strip(_TABLE_DELIMITER_CHARACTERS)


def _table_starts(
    body: str, next_line: str, row: int, reading: _Reading, *, indented_header: bool
) -> bool:
    next_indent, next_body = _indent(next_line)
    if next_indent >= 4 or not _possible_table_delimiter(next_body):
        return False
    if reading.cmark:
        # An ordinary Setext dash line takes priority over the cmark extension.
        if _SETEXT.fullmatch(next_body):
            return False
    elif "|" not in body:
        return False
    header = _pipe_cells(body)
    delimiter = _pipe_cells(next_body)
    if (
        indented_header
        or header is None
        or delimiter is None
        or not any(header)
        or len(header) != len(delimiter)
        or not all(_TABLE_CELL_DELIMITER.fullmatch(cell) for cell in delimiter)
    ):
        raise UncertainMarkdown(row, "possibly ambiguous GFM table delimiter")
    return True


def _read_headings(
    lines: list[str],
    reading: _Reading,
    *,
    conserve_inline_tags: bool = False,
    top_level_only: bool = False,
    through_row: int | None = None,
) -> set[tuple[int, int]]:
    positions: set[tuple[int, int]] = set()
    container: _Container | None = None
    paragraph: int | None = None
    html_end: re.Pattern[str] | None = None
    fence: tuple[str, int] | None = None
    table = False
    table_delimiter_row = 0
    skipping_nested = False

    # Leave the next physical row available to the table lookahead.
    relevant_rows = lines if through_row is None else lines[:through_row]
    for row, line in enumerate(relevant_rows, start=1):
        if row == 1 and reading.cmark:
            line = line.removeprefix("\ufeff")
        line = line.expandtabs(4)
        indent, body = _indent(line)
        if table:
            if row == table_delimiter_row or (indent < 4 and body.startswith("|")):
                continue
            if body and (indent >= 4 or not _ATX.match(body)):
                raise UncertainMarkdown(row, "table has a non-pipe row without a blank boundary")
            table = False

        if container is not None:
            if top_level_only and container.marker == ">" and indent >= 4 and body.startswith(">"):
                raise UncertainMarkdown(row, "ambiguous continuation of an indented block quote")
            if container.marker == ">" and indent < 4 and body.startswith(">"):
                line = body[1:].removeprefix(" ")
            elif container.marker != ">" and (not body or indent >= container.margin):
                line = line[container.margin :]
            else:
                if paragraph is not None and _can_continue_without_prefix(
                    body,
                    indent,
                    reading,
                    row,
                    container,
                    conserve_inline_tags=conserve_inline_tags,
                ):
                    if skipping_nested:
                        raise UncertainMarkdown(row, "possible lazy outdent after nested content")
                    continue
                container = None
                paragraph = None
                html_end = None
                fence = None
                skipping_nested = False
            indent, body = _indent(line)
            if skipping_nested:
                # The outer prefix keeps these rows inside the container.
                # Before accepting an outdent, still check possible lazy continuation.
                paragraph = row if body else None
                continue

        if fence is not None:
            if indent < 4 and _closes_fence(body, fence):
                fence = None
            continue
        if html_end is not None:
            if html_end is not _BLANK_LINE_END:
                if html_end.search(body):
                    html_end = None
                continue
            if body:
                continue
            html_end = None

        if not body:
            paragraph = None
            continue
        paragraph_open = paragraph is not None
        if reading.tables:
            if (
                container is not None
                and paragraph_open
                and indent < 4
                and (
                    _possible_table_delimiter(body)
                    and not _SETEXT.fullmatch(body)
                    and not _THEMATIC.fullmatch(body)
                )
            ):
                raise UncertainMarkdown(row, "possible GFM table inside a container")
            if (
                container is None
                and row < len(lines)
                and (indent < 4 or (reading.cmark and paragraph_open))
                and _table_starts(
                    body,
                    lines[row].expandtabs(4),
                    row,
                    reading,
                    indented_header=indent >= 4,
                )
            ):
                table = True
                table_delimiter_row = row + 1
                paragraph = None
                continue

        if indent >= 4:
            # Indented code cannot interrupt an open paragraph. In either state
            # the row cannot open a heading or a new literal block.
            continue

        if paragraph is not None and _SETEXT.fullmatch(body):
            if not top_level_only or container is None:
                positions.add((paragraph, 1 if body.startswith("=") else 2))
            paragraph = None
            continue
        if _THEMATIC.fullmatch(body):
            paragraph = None
            continue

        item = _opening_item(body, paragraph_open=paragraph_open)
        if body.startswith(">") or item is not None:
            if container is not None:
                if top_level_only:
                    skipping_nested = True
                    paragraph = row
                    continue
                raise UncertainMarkdown(row, "nested block quote or list")
            paragraph = None
            if body.startswith(">"):
                container = _Container(">", indent + 1)
                line = body[1:].removeprefix(" ")
            else:
                assert item is not None
                rest = body[item.end() :]
                padding, item_body = _indent(rest)
                if not item_body:
                    raise UncertainMarkdown(row, "empty list item")
                margin = padding if padding <= 4 else 1
                container = _Container(item.group(0)[-1], indent + item.end() + margin)
                line = rest[margin:]
            indent, body = _indent(line)
            if not body or indent >= 4:
                continue
            if body.startswith(">") or (_LIST.match(body) and not _THEMATIC.fullmatch(body)):
                if top_level_only:
                    skipping_nested = True
                    paragraph = row
                    continue
                raise UncertainMarkdown(row, "nested block quote or list")
            if _THEMATIC.fullmatch(body):
                continue

        atx = _ATX.match(body)
        if atx is not None:
            if not top_level_only or container is None:
                positions.add((row, len(atx.group(0))))
            paragraph = None
            continue
        fence = _opening_fence(body, reading)
        if fence is not None:
            paragraph = None
            continue
        end = _html_block_end(
            body,
            reading,
            paragraph_open=paragraph is not None,
            conserve_inline_tags=conserve_inline_tags,
        )
        if end is not None:
            paragraph = None
            if end is _BLANK_LINE_END or not end.search(body):
                html_end = end
            continue
        if paragraph is None:
            if _REFERENCE.match(body):
                raise UncertainMarkdown(row, "possible link reference definition")
            paragraph = row

    return positions


def _physical_lines(text: str) -> list[str]:
    # splitlines() would create fictitious Markdown rows at form feeds and NELs.
    return re.split(r"\r\n|\r|\n", text.replace("\0", "\ufffd"))


def security_reporting_body(context: ReplacementContext) -> str:
    """Render the selected reporting block with one final line break."""
    return build_security_reporting_section(context).rstrip("\r\n") + "\n"


def known_security_reporting_bodies(context: ReplacementContext) -> set[str]:
    """Build the shipped body and prior output supported by the known inputs."""
    template = replace(
        context,
        host_provider="github",
        security_reporting_mode="both",
        security_contact=None,
        security_contact_section=None,
    )
    stock = security_reporting_body(template)
    known = {stock, security_reporting_body(context)}
    repository_only = replace(template, security_reporting_mode=None)
    for rule in build_replacement_rules(repository_only):
        if "SECURITY.md" in rule.paths:
            stock, _ = rule.replace(stock)
    known.add(stock)
    contact_sections = [context.security_contact_section]
    if context.security_contact is not None and context.security_contact_section is not None:
        contact_sections.append(None)
    for contact_section in contact_sections:
        compatible = replace(context, security_contact_section=contact_section)
        has_contact = compatible.security_contact is not None or contact_section is not None
        if compatible.host_provider == "azure-devops-services":
            azure = compatible.azure_devops
            assert azure is not None
            prior_contexts = (
                replace(
                    compatible,
                    azure_devops=replace(
                        azure,
                        security_intake_policy=mode,
                        security_product_enablement=product,
                    ),
                )
                for mode in AZURE_DEVOPS_SECURITY_INTAKE_POLICIES
                if mode != "security-contact" or has_contact
                for product in AZURE_DEVOPS_SECURITY_PRODUCT_POLICIES
            )
        else:
            modes = (
                ("both", "contact-only", "github-private-only")
                if has_contact
                else ("github-private-only",)
            )
            prior_contexts = (replace(compatible, security_reporting_mode=mode) for mode in modes)
        for prior in prior_contexts:
            raw = security_reporting_body(prior)
            known.add(raw)
            for rule in build_replacement_rules(prior):
                if "SECURITY.md" in rule.paths:
                    raw, _ = rule.replace(raw)
            known.add(raw)
    return known


def match_owned_markdown_rows(text: str, start: int, template: str) -> int | None:
    """Return the exact source endpoint for complete owned rows."""
    rows = template.replace("\r\n", "\n").removesuffix("\n").split("\n")
    offset = start
    for index, row in enumerate(rows):
        if not text.startswith(row, offset):
            return None
        offset += len(row)
        if text.startswith("\r\n", offset):
            offset += 2
        elif text.startswith("\n", offset):
            offset += 1
        elif offset != len(text) or index != len(rows) - 1:
            return None
    return offset


def reporting_heading_inventory(
    lines: list[str], *, through_row: int | None = None
) -> tuple[set[tuple[int, int]], set[tuple[int, int]], set[tuple[int, int]]]:
    """Return agreed live headings, all live headings, and optional earlier stops."""
    readings = [_read_headings(lines, reading, through_row=through_row) for reading in _READINGS]
    agreed = set.intersection(*readings)
    live = set().union(*readings)
    boundaries = live.copy()
    for reading in _READINGS:
        try:
            boundaries.update(
                _read_headings(lines, reading, conserve_inline_tags=True, through_row=through_row)
            )
        except UncertainMarkdown:
            # Early stops are optional. All actual readings were already checked.
            continue
    return agreed, live, boundaries


def reporting_contains_owned_fragment(
    body: str,
    known_bodies: set[str],
) -> bool:
    """Block whole-section replacement when known owned text is still recognizable."""
    source_rows = {row.strip(" \t") for row in _physical_lines(body)}
    if AZURE_SECURITY_REPORTING_WARNING in source_rows:
        return True
    for candidate in known_bodies:
        candidate_rows = [
            row.strip(" \t") for row in _physical_lines(candidate) if row.strip(" \t")
        ]
        if len(candidate_rows) > 2 and (
            candidate_rows[1] in source_rows
            or candidate_rows[-1] in source_rows
            or any(row.startswith("### ") and row in source_rows for row in candidate_rows[1:])
        ):
            return True
    return False


def confirmed_security_report_end(text: str, start: int, known_bodies: set[str]) -> int | None:
    """Find the longest complete owned reporting block at this heading."""
    endpoints = (match_owned_markdown_rows(text, start, body) for body in known_bodies)
    return max((end for end in endpoints if end is not None), default=None)


def splice_owned_markdown(
    text: str, start: int, end: int, next_row: int, replacement: str
) -> tuple[str, tuple[int, int]]:
    """Preserve original characters and line endings outside the replaced span."""
    if end == len(text) and not text.endswith(("\n", "\r")):
        replacement = replacement.removesuffix("\n")
    if text[start:next_row].endswith("\r\n"):
        replacement = replacement.replace("\r\n", "\n").replace("\n", "\r\n")
    return text[:start] + replacement + text[end:], (start, start + len(replacement))


def replace_security_reporting_section(
    text: str,
    context: ReplacementContext,
) -> tuple[str, tuple[int, int] | None, bool]:
    """Return rendered text, its owned span, and whether a local section was kept."""
    heading = "## Reporting a Vulnerability"
    end_heading = "### What to Include"
    lines = _physical_lines(text)
    literal_rows = [row for row, source in enumerate(lines, 1) if source == heading]
    if not literal_rows:
        LOGGER.warning("SECURITY.md: required Reporting a Vulnerability section was not found.")
        return text, None, False

    offsets = [0] + [match.end() for match in re.finditer(r"\r\n|\r|\n", text)]
    known_bodies = known_security_reporting_bodies(context)
    replacement = security_reporting_body(context)
    first_row = literal_rows[0]
    first_start = offsets[first_row - 1]
    end = confirmed_security_report_end(text, first_start, known_bodies)
    try:
        if (
            end is not None
            and all(offsets[row - 1] < end for row in literal_rows[1:])
            and all(
                (first_row, 2) in _read_headings(lines, reading, through_row=first_row)
                for reading in _READINGS
            )
        ):
            # Complete owned text supplies its own endpoint. Later Markdown,
            # including a custom contact body, is unnecessary for this proof.
            updated, span = splice_owned_markdown(
                text, first_start, end, offsets[first_row], replacement
            )
            return updated, span, False
        last_relevant_row = literal_rows[-1]
        if context.has_explicit_reporting_selection:
            # Keep every possible duplicate start and end marker in the parse.
            last_relevant_row = max(
                (row for row, source in enumerate(lines, 1) if source == end_heading),
                default=last_relevant_row,
            )
            last_relevant_row = max(last_relevant_row, literal_rows[-1])
        agreed, live, boundaries = reporting_heading_inventory(lines, through_row=last_relevant_row)
    except UncertainMarkdown as error:
        raise PlaceholderError(
            f"SECURITY.md: cannot prove the reporting section boundary ({error})."
        ) from error

    starts = sorted(row for row, level in live if level == 2 and lines[row - 1] == heading)
    if not starts:
        LOGGER.warning("SECURITY.md: required Reporting a Vulnerability section was not found.")
        return text, None, False

    start_row = starts[0]
    if (start_row, 2) not in agreed:
        raise PlaceholderError("SECURITY.md: Markdown readings disagree on the reporting heading.")
    start = offsets[start_row - 1]
    next_row = offsets[start_row] if start_row < len(offsets) else len(text)
    owned_end = confirmed_security_report_end(text, start, known_bodies)
    if any(owned_end is None or offsets[row - 1] >= owned_end for row in starts[1:]):
        raise PlaceholderError("SECURITY.md: multiple live Reporting a Vulnerability headings.")

    if owned_end is None:
        if not context.has_explicit_reporting_selection:
            LOGGER.warning(
                "SECURITY.md: kept unrecognized reporting text without an explicit reporting selection."
            )
            return text, None, True
        markers = [
            row
            for row, level in live
            if level == 3 and row > start_row and lines[row - 1] == end_heading
        ]
        if not markers:
            raise PlaceholderError(
                "SECURITY.md: unknown reporting text has no live What to Include heading."
            )
        marker = min(markers)
        if (marker, 3) not in agreed:
            raise PlaceholderError(
                "SECURITY.md: Markdown readings disagree on the first What to Include heading "
                f"at line {marker}."
            )
        earlier = (row for row, level in boundaries if start_row < row < marker and level <= 2)
        end_row = min(earlier, default=marker)
        owned_end = offsets[end_row - 1]
        if reporting_contains_owned_fragment(text[next_row:owned_end], known_bodies):
            raise PlaceholderError(
                "SECURITY.md: the reporting text contains known material without a proven end. "
                "Compare with the previous generated text and keep any local edits when restoring "
                "the managed block, or update the reporting instructions manually."
            )
        replacement += "\n"
        if end_row == start_row + 1:
            warning = "SECURITY.md: filled the empty reporting section for the selected mode."
        else:
            warning = (
                f"SECURITY.md: replaced unrecognized reporting text on original lines "
                f"{start_row + 1} through {end_row - 1} for the selected mode. "
                "Compare with the original and restore any required local text."
            )
        if end_row < marker:
            warning += f" Original line {end_row} and all later text stay."
        LOGGER.warning(warning)

    updated, span = splice_owned_markdown(text, start, owned_end, next_row, replacement)
    return updated, span, False


ISSUE_CHOOSER_CONFIG = ".github/ISSUE_TEMPLATE/config.yml"
CONFIG_SECURITY_HEADER = (
    "  # =============================================================================\n"
    "  # SECURITY LINK CONFIGURATION\n"
    "  # =============================================================================\n"
    "  # CUSTOMIZE: Replace `OWNER/REPO` with your org/repo name.\n"
    "  # GHES users must also replace github.com with their GHES host.\n"
)
CONFIG_SECURITY_CURRENT = (
    CONFIG_SECURITY_HEADER
    + "  # The issue chooser links to SECURITY.md, which is always reachable and\n"
    "  # documents the reporting path for the configured security reporting mode.\n"
    "  - name: Security Vulnerabilities\n"
    "    url: https://github.com/OWNER/REPO/blob/HEAD/SECURITY.md\n"
    "    about: Report security issues privately using the instructions in SECURITY.md. Do not open a public issue."
)
# The two managed shapes before the chooser started routing all modes through SECURITY.md.
CONFIG_SECURITY_LEGACY = (
    CONFIG_SECURITY_HEADER + "  # Security reports are handled through SECURITY.md in this mode.\n"
    "  # Keep this link pointed at the policy file unless you intentionally\n"
    "  # replace it with a validated external contact URL.\n"
    "  - name: Security Vulnerabilities\n"
    "    url: https://github.com/OWNER/REPO/blob/HEAD/SECURITY.md\n"
    "    about: Report security issues using the private contact instructions in SECURITY.md. Do not open a public issue.",
    CONFIG_SECURITY_HEADER
    + "  # Private vulnerability reporting must be enabled in GitHub settings\n"
    "  # before this direct advisory-reporting URL can receive reports.\n"
    "  - name: Security Vulnerabilities\n"
    "    url: https://github.com/OWNER/REPO/security/advisories/new\n"
    "    about: Report security issues privately. Maintainers must enable private vulnerability reporting before relying on this link.",
)


def config_link_source_variants(value: str, context: ReplacementContext) -> tuple[str, ...]:
    """Return shipped and repository-expanded forms of a managed chooser block."""
    if context.repository is None:
        return (value,)
    expanded = value
    for rule in build_replacement_rules(context):
        if ISSUE_CHOOSER_CONFIG in rule.paths:
            expanded, _ = rule.replace(expanded)
    return (value, expanded) if expanded != value else (value,)


@dataclass(frozen=True)
class ConfigContactIdentity:
    """Fields identifying one occurrence in the chooser list."""

    row: int
    keys: tuple[str, ...]
    values: tuple[tuple[str, str], ...]
    has_merge_key: bool = False


@dataclass(frozen=True)
class ConfigContactList:
    """Source locations for a top-level chooser list and its entry fields."""

    first_row: int
    end_row: int
    fields_by_row: Mapping[int, Sequence[tuple[str, int]]]
    identities: tuple[ConfigContactIdentity, ...]
    multiline_rows: frozenset[int] = frozenset()
    unknown_fields_by_row: Mapping[int, tuple[str, ...]] = field(default_factory=dict)


def is_simple_yaml_value(text: str) -> bool:
    """Recognize a single-line plain value in the standalone chooser shape."""
    return (
        bool(text)
        and text[0] not in "#!&*{},[]|>%@`\"'?:-"
        and re.search(r":(?:\s|$)|\s#", text) is None
    )


def flat_config_contact_list(source: Sequence[str]) -> tuple[bool, ConfigContactList | None]:
    """Read the ordinary block chooser without requiring an installed YAML parser."""
    root_key: str | None = None
    first_row: int | None = None
    end_row = len(source)
    entry_fields: list[tuple[str, int]] | None = None
    fields_by_row: dict[int, Sequence[tuple[str, int]]] = {}
    for row, line in enumerate(source):
        if not line.strip() or line.lstrip(" ").startswith("#"):
            continue
        root = re.fullmatch(r"([a-zA-Z_][\w-]*):(?: +(\S.*))? *", line)
        if root:
            if root_key == "contact_links":
                end_row = row
            root_key = None
            entry_fields = None
            key, value = root.groups()
            if value is not None:
                if key == "contact_links" or not is_simple_yaml_value(value):
                    return False, None
            else:
                root_key = key
                if key == "contact_links":
                    if first_row is not None:
                        return False, None
                    first_row = row + 1
            continue

        entry = re.fullmatch(r"  - name: +(\S.*)", line)
        if root_key is not None and entry and is_simple_yaml_value(entry[1]):
            entry_fields = [("name", row)]
            if root_key == "contact_links":
                fields_by_row[row] = entry_fields
            continue

        field = re.fullmatch(r"    ([a-zA-Z_][\w-]*): +(\S.*)", line)
        if entry_fields is None or not field or not is_simple_yaml_value(field[2]):
            return False, None
        entry_fields.append((field[1], row))

    if first_row is None:
        return True, None
    identities = tuple(
        ConfigContactIdentity(
            row,
            tuple(key for key, _ in fields),
            tuple(
                (key, source[field_row].partition(": ")[2].strip())
                for key, field_row in fields
                if key in {"name", "url"}
            ),
        )
        for row, fields in fields_by_row.items()
    )
    return True, ConfigContactList(first_row, end_row, fields_by_row, identities)


CONFIG_EMPTY_CONTACTS_NOTE = "# CUSTOMIZE: Uncomment contact_links below before enabling a contact when the key is commented out."
CONFIG_EMPTY_CONTACTS_KEY = "# contact_links: # Uncomment this key before enabling a contact below."


def normalize_empty_config_contacts(text: str, *, restore: bool = False) -> str:
    """Change only the precisely owned empty chooser key, preserving other bytes."""
    lines = text.splitlines(keepends=True)
    source = [line.rstrip("\r\n") for line in lines]
    expected = CONFIG_EMPTY_CONTACTS_KEY if restore else "contact_links:"
    rows = [row for row, line in enumerate(source) if line == expected]
    if len(rows) != 1:
        return text
    row = rows[0]
    if row == 0 or source[row - 1] != CONFIG_EMPTY_CONTACTS_NOTE:
        return text
    for line in source[row + 1 :]:
        if not line.strip() or line.lstrip(" ").startswith("#"):
            continue
        if line.startswith((" ", "\t")):
            return text
        break
    if restore:
        declared, _ = config_contact_list(text, source)
        if declared:
            return text
        ending = lines[row][len(source[row]) :]
        lines[row] = "contact_links:" + ending
        candidate = "".join(lines)
        candidate_source = [line.rstrip("\r\n") for line in lines]
        declared, layout = config_contact_list(candidate, candidate_source)
        if not declared or layout is None or layout.identities:
            return text
        return candidate
    try:
        declared, layout = config_contact_list(text, source)
    except PlaceholderError as error:
        LOGGER.warning(
            "Skipping optional empty chooser normalization; preserving the chooser unchanged: %s",
            error,
        )
        return text
    if not declared or layout is None or layout.identities:
        return text
    ending = lines[row][len(source[row]) :]
    lines[row] = CONFIG_EMPTY_CONTACTS_KEY + ending
    return "".join(lines)


def chooser_yaml_key(key: Any, yaml_module: Any) -> str:
    """Name the field that occurs at a source node."""
    if isinstance(key, yaml_module.ScalarNode):
        return str(key.value)
    return f"complex key on line {key.start_mark.line + 1}"


def chooser_unknown_fields(entry: Any, yaml_module: Any) -> tuple[str, ...]:
    """Find unowned field paths for a managed entry that cannot be replaced."""
    pending: list[tuple[str, Any]] = [("", entry)]
    fields: list[str] = []
    expanded: set[int] = set()
    while pending:
        path, node = pending.pop()
        if id(node) in expanded:
            # The reference still has a source path. Its shared fields are
            # enumerated at the first occurrence of the collection.
            fields.append(path)
            continue
        if isinstance(node, (yaml_module.MappingNode, yaml_module.SequenceNode)):
            expanded.add(id(node))
        if isinstance(node, yaml_module.MappingNode):
            for key, value in node.value:
                name = chooser_yaml_key(key, yaml_module)
                field_path = f"{path}.{name}" if path else name
                if path or name not in {"name", "url", "about"}:
                    fields.append(field_path)
                pending.append((field_path, value))
        elif isinstance(node, yaml_module.SequenceNode):
            for index, value in enumerate(node.value):
                pending.append((f"{path}[{index}]", value))
    return tuple(sorted(set(fields)))


def config_contact_list(text: str, source: Sequence[str]) -> tuple[bool, ConfigContactList | None]:
    """Return whether contact_links is declared and any verified writable rows."""
    flat, layout = flat_config_contact_list(source)
    if flat:
        return layout is not None, layout
    try:
        yaml_module = importlib.import_module("yaml")
    except ImportError as error:
        raise PlaceholderError(
            f"{ISSUE_CHOOSER_CONFIG}: install PyYAML to verify managed contact link boundaries."
        ) from error
    try:
        document = yaml_module.compose(text, Loader=yaml_module.SafeLoader)
    except yaml_module.YAMLError as error:
        raise PlaceholderError(f"{ISSUE_CHOOSER_CONFIG}: invalid YAML ({error}).") from error
    except RecursionError as error:
        raise PlaceholderError(
            f"{ISSUE_CHOOSER_CONFIG}: cannot read a deeply nested chooser."
        ) from error
    if not isinstance(document, yaml_module.MappingNode):
        return False, None
    contact_fields = [
        (key, value)
        for key, value in document.value
        if isinstance(key, yaml_module.ScalarNode)
        and key.tag == "tag:yaml.org,2002:str"
        and key.value == "contact_links"
    ]
    if len(contact_fields) > 1:
        raise PlaceholderError(
            f"{ISSUE_CHOOSER_CONFIG}: found multiple top-level contact_links keys."
        )
    if not contact_fields:
        return False, None
    key, links = contact_fields[0]
    header_row = key.end_mark.line
    implicit_empty_list = (
        not document.flow_style
        and isinstance(links, yaml_module.ScalarNode)
        and links.tag == "tag:yaml.org,2002:null"
        and not links.value
        and links.start_mark.index == links.end_mark.index
        and links.start_mark.line == header_row
        and header_row < len(source)
        and re.fullmatch(
            r"""(?:contact_links|"contact_links"|'contact_links')[ \t]*:[ \t]*(?:#.*)?""",
            source[header_row],
        )
        is not None
    )
    if not implicit_empty_list and (
        not isinstance(links, yaml_module.SequenceNode) or not links.value
    ):
        return True, None
    marker_indices = {document.start_mark.index, links.start_mark.index}
    try:
        events = tuple(yaml_module.parse(text, Loader=yaml_module.SafeLoader))
    except RecursionError as error:
        raise PlaceholderError(
            f"{ISSUE_CHOOSER_CONFIG}: cannot read a deeply nested chooser."
        ) from error
    shared_anchors = {
        event.anchor
        for event in events
        if isinstance(event, (yaml_module.MappingStartEvent, yaml_module.SequenceStartEvent))
        and event.start_mark.index in marker_indices
        and event.anchor is not None
    }
    if links.start_mark.index < key.end_mark.index or any(
        isinstance(event, yaml_module.AliasEvent) and event.anchor in shared_anchors
        for event in events
    ):
        raise PlaceholderError(f"{ISSUE_CHOOSER_CONFIG}: contact_links is shared by a YAML alias.")
    if implicit_empty_list:
        # A comment-only block has no sequence coordinates. Use the physical
        # rows after the literal key, stopping before the next semantic line.
        first = header_row + 1
        end = first
        while end < len(source) and (
            not source[end].strip() or source[end].lstrip(" ").startswith("#")
        ):
            end += 1
        return True, ConfigContactList(first, end, {}, ())
    if links.flow_style or links.start_mark.column != 2:
        raise PlaceholderError(
            f"{ISSUE_CHOOSER_CONFIG}: managed contact links require a block list indented two spaces."
        )
    first = key.end_mark.line + 1
    end = min(links.end_mark.line + bool(links.end_mark.column), len(source))
    multiline = frozenset(
        row
        for event in events
        if isinstance(event, yaml_module.ScalarEvent)
        for row in range(
            event.start_mark.line + 1, event.end_mark.line + bool(event.end_mark.column)
        )
        if first <= row < end
    )
    entries = [
        entry
        for entry in links.value
        if isinstance(entry, yaml_module.MappingNode)
        and not entry.flow_style
        and links.start_mark.index <= entry.start_mark.index < links.end_mark.index
    ]
    fields_by_row = {
        int(entry.start_mark.line): tuple(
            (chooser_yaml_key(key, yaml_module), int(value.end_mark.line))
            for key, value in entry.value
        )
        for entry in entries
    }
    identities = tuple(
        ConfigContactIdentity(
            int(entry.start_mark.line),
            tuple(chooser_yaml_key(key, yaml_module) for key, _ in entry.value),
            tuple(
                (key.value, value.value.strip())
                for key, value in entry.value
                if isinstance(key, yaml_module.ScalarNode)
                and key.value in {"name", "url"}
                and isinstance(value, yaml_module.ScalarNode)
                and value.tag == "tag:yaml.org,2002:str"
            ),
            any(
                isinstance(key, yaml_module.ScalarNode) and key.tag == "tag:yaml.org,2002:merge"
                for key, _ in entry.value
            ),
        )
        for entry in links.value
        if isinstance(entry, yaml_module.MappingNode)
    )
    discussions_name = CONFIG_DISCUSSIONS_ENTRY.split("\n", 1)[0]
    discussions_rows = {
        discussions_name,
        discussions_name.replace("Questions & Discussions", "💬 Questions & Discussions"),
    }
    unknown_fields = {
        int(entry.start_mark.line): chooser_unknown_fields(entry, yaml_module)
        for entry in entries
        if source[entry.start_mark.line] in discussions_rows
    }
    return True, ConfigContactList(first, end, fields_by_row, identities, multiline, unknown_fields)


def check_selected_chooser_security_link(
    layout: ConfigContactList | None,
    context: ReplacementContext,
    migrated_rows: set[int],
) -> None:
    """Check unmigrated entries for a current, ambiguous, or missing managed link."""
    current = {
        variant.splitlines()[-2].removeprefix("    url: ")
        for variant in config_link_source_variants(CONFIG_SECURITY_CURRENT, context)
    }
    legacy_direct = {
        variant.splitlines()[-2].removeprefix("    url: ")
        for variant in config_link_source_variants(CONFIG_SECURITY_LEGACY[1], context)
    }
    name = CONFIG_SECURITY_CURRENT.splitlines()[-3].removeprefix("  - name: ")
    if layout is not None:
        managed_count = len(migrated_rows)
        remaining = migrated_rows.copy()
        for identity in layout.identities:
            if identity.row in remaining:
                remaining.remove(identity.row)
                continue
            if identity.has_merge_key:
                raise PlaceholderError(
                    f"{ISSUE_CHOOSER_CONFIG}: cannot verify security link identity through "
                    f"a YAML merge on line {identity.row + 1}."
                )
            if ("name", name) not in identity.values:
                continue
            urls = {value for key, value in identity.values if key == "url"}
            if legacy_direct.intersection(urls):
                raise PlaceholderError(
                    f"{ISSUE_CHOOSER_CONFIG}: cannot replace a customized legacy security link "
                    f"on line {identity.row + 1}."
                )
            if current.intersection(urls):
                if identity.keys.count("name") != 1 or identity.keys.count("url") != 1:
                    raise PlaceholderError(
                        f"{ISSUE_CHOOSER_CONFIG}: managed security link has ambiguous URL fields."
                    )
                managed_count += 1
        if managed_count > 1:
            raise PlaceholderError(
                f"{ISSUE_CHOOSER_CONFIG}: found multiple managed security links."
            )
        if managed_count:
            return
    LOGGER.warning(
        "%s: selected reporting mode found no managed security link.", ISSUE_CHOOSER_CONFIG
    )


def replace_config_security_block(
    text: str,
    context: ReplacementContext,
) -> tuple[str, int]:
    """Migrate recognized old adopter links without changing other chooser entries."""
    lines = text.splitlines(keepends=True)
    source = [line.rstrip("\r\n") for line in lines]
    candidates = [
        variant.splitlines()
        for block in CONFIG_SECURITY_LEGACY
        for variant in config_link_source_variants(block, context)
    ]
    possible = [
        (start, start + len(block))
        for start, row in enumerate(source)
        if row == candidates[0][0]
        for block in candidates
        if source[start : start + len(block)] == block
    ]
    if not possible and not context.security_reporting_mode_selected:
        return text, 0

    _, layout = config_contact_list(text, source)
    if layout is None:
        if context.security_reporting_mode_selected:
            check_selected_chooser_security_link(layout, context, set())
        return text, 0
    owned: list[tuple[int, int]] = []
    for start, stop in possible:
        # A managed source block always ends with name, URL and about on three lines.
        fields = layout.fields_by_row.get(stop - 3)
        if fields is None or start < layout.first_row:
            continue
        keys = [key for key, _ in fields]
        repeated = [field for field in ("name", "url", "about") if keys.count(field) != 1]
        if repeated:
            raise PlaceholderError(
                f"{ISSUE_CHOOSER_CONFIG}: managed security link has ambiguous fields {', '.join(repeated)}."
            )
        if ("about", stop - 1) not in fields:
            raise PlaceholderError(
                f"{ISSUE_CHOOSER_CONFIG}: cannot confirm the end of the managed security link's about field."
            )
        owned.append((start, stop))
    if len(owned) > 1:
        raise PlaceholderError(f"{ISSUE_CHOOSER_CONFIG}: found multiple managed security links.")
    if context.security_reporting_mode_selected:
        check_selected_chooser_security_link(layout, context, {stop - 3 for _, stop in owned})
    if not owned:
        return text, 0

    start, stop = owned[0]
    line_ending = lines[start][len(source[start]) :]
    replacement = CONFIG_SECURITY_CURRENT.replace("\n", line_ending)
    replacement += lines[stop - 1][len(source[stop - 1]) :]
    return "".join(lines[:start]) + replacement + "".join(lines[stop:]), 1


def bug_security_notice(context: ReplacementContext) -> str:
    """Return the bug-report top-of-form security notice for the selected mode."""
    if context.security_reporting_mode == "contact-only":
        return (
            "        **Security Notice:** If you are reporting a security vulnerability, "
            "do NOT use this form.\n"
            "        Report it using the private contact instructions in\n"
            "        [SECURITY.md](https://github.com/OWNER/REPO/blob/HEAD/SECURITY.md)."
        )
    return (
        "        **Security Notice:** If you are reporting a security vulnerability, "
        "do NOT use this form.\n"
        "        Report it through the repository's\n"
        "        [private vulnerability reporting form](https://github.com/OWNER/REPO/security/advisories/new)\n"
        "        after maintainers have enabled private vulnerability reporting in GitHub settings.\n"
        "        If that form is unavailable, review\n"
        "        [SECURITY.md](https://github.com/OWNER/REPO/blob/HEAD/SECURITY.md)."
    )


def bug_security_checkbox_label(context: ReplacementContext) -> str:
    """Return the bug-report security pre-flight checkbox label."""
    if context.security_reporting_mode == "contact-only":
        return (
            "        - label: This is NOT a security vulnerability "
            "(report those using SECURITY.md)"
        )
    return (
        "        - label: This is NOT a security vulnerability "
        "(report those using SECURITY.md or the private reporting form)"
    )


def bug_severity_security_notice(context: ReplacementContext) -> str:
    """Return the bug-report severity-field security notice."""
    if context.security_reporting_mode == "contact-only":
        return (
            "        For security vulnerabilities, do NOT use this form. Report privately\n"
            "        using the contact instructions in SECURITY.md."
        )
    return (
        "        For security vulnerabilities, do NOT use this form. Report privately\n"
        "        via the private vulnerability reporting form after maintainers enable it\n"
        "        in GitHub settings, or review SECURITY.md."
    )


BUG_FORM = ".github/ISSUE_TEMPLATE/bug_report.yml"
BugFieldPath = tuple[str | int, ...]
BUG_BLOCK_SCALARS = {"|", "|-", "|+", ">", ">-", ">+"}


@dataclass(frozen=True)
class BugFormField:
    """Physical rows and source value of a block-form YAML node."""

    start: int
    stop: int
    value: str


def is_bug_form_flow_list(value: str) -> bool:
    """Recognize a complete one-line list of strings without interpreting its contents."""
    try:
        items = json.loads(value)
    except ValueError:
        try:
            yaml_module = importlib.import_module("yaml")
        except ImportError:
            return False
        try:
            node = yaml_module.compose(value, Loader=yaml_module.SafeLoader)
        except yaml_module.YAMLError:
            return False
        return isinstance(node, yaml_module.SequenceNode) and all(
            isinstance(item, yaml_module.ScalarNode) and item.tag == "tag:yaml.org,2002:str"
            for item in node.value
        )
    return isinstance(items, list) and all(isinstance(item, str) for item in items)


def bug_form_fields(source: list[str]) -> dict[BugFieldPath, BugFormField]:
    """Index the form's simple block YAML and refuse ambiguous syntax before editing."""
    fields: dict[BugFieldPath, BugFormField] = {}
    parents: dict[int, BugFieldPath] = {0: ()}
    containers: dict[BugFieldPath, type] = {(): str}
    document_start_seen = False
    row = 0
    while row < len(source):
        line = source[row]
        if not line.strip(" ") or line.lstrip(" ").startswith("#"):
            row += 1
            continue
        if line == "---" and not fields and not document_start_seen:
            document_start_seen = True
            row += 1
            continue
        content = line.lstrip(" ")
        indent = len(line) - len(content)
        parents = {depth: path for depth, path in parents.items() if depth <= indent}
        parent = parents.get(indent)
        if parent is None:
            previous = next(reversed(fields), ())
            raise PlaceholderError(
                f"{BUG_FORM}: unsupported YAML indentation after field {previous} at line {row + 1}."
            )
        sequence = content.startswith("- ")
        kind = int if sequence else str
        if containers.setdefault(parent, kind) != kind:
            raise PlaceholderError(
                f"{BUG_FORM}: ambiguous YAML collection {parent} at line {row + 1}."
            )
        if sequence:
            parent += (row,)
            content = content[2:]
            indent += 2
        match = re.fullmatch(r"([A-Za-z_][\w-]*):(?: (.*))?", content)
        if match:
            if sequence:
                parents[indent] = parent
                containers[parent] = str
            path = (*parent, match[1])
            value = match[2] or ""
        elif sequence:
            path = parent
            value = content
        else:
            raise PlaceholderError(
                f"{BUG_FORM}: unsupported YAML field in {parent} at line {row + 1}."
            )
        if path in fields:
            raise PlaceholderError(f"{BUG_FORM}: duplicate YAML field {path}.")
        if not value.startswith(("'", '"', "[", "{")):
            value = re.split(r"[ \t]+#", value, maxsplit=1)[0].rstrip(" \t")
        stop = row + 1
        if not value:
            parents[indent + 2] = path
        elif value in BUG_BLOCK_SCALARS:
            # The first content row sets the indentation of an implicit block scalar.
            first_indent = None
            while stop < len(source):
                tail = source[stop].lstrip(" ")
                depth = len(source[stop]) - len(tail)
                if tail and depth <= indent:
                    break
                if tail:
                    if first_indent is None:
                        first_indent = depth
                    elif depth < first_indent:
                        raise PlaceholderError(
                            f"{BUG_FORM}: ambiguous block scalar {path} at line {stop + 1}."
                        )
                stop += 1
        elif value.startswith('"'):
            try:
                parsed = json.loads(value)
            except ValueError as error:
                raise PlaceholderError(
                    f"{BUG_FORM}: unsupported quoted YAML field {path}."
                ) from error
            if not isinstance(parsed, str):
                raise PlaceholderError(f"{BUG_FORM}: unsupported YAML field {path}.")
            if path[-1] in {"type", "id"}:
                value = parsed
        elif value.startswith("'"):
            quoted = re.fullmatch(r"'((?:[^']|'')*)'(?:[ \t]+#.*)?", value)
            if not quoted:
                raise PlaceholderError(f"{BUG_FORM}: unsupported quoted YAML field {path}.")
            if path[-1] in {"type", "id"}:
                value = quoted[1].replace("''", "'")
        elif value != value.lstrip() or not (
            is_simple_yaml_value(value) or (value.startswith("[") and is_bug_form_flow_list(value))
        ):
            raise PlaceholderError(
                f"{BUG_FORM}: unsupported YAML value for {path} at line {row + 1}."
            )
        fields[path] = BugFormField(row, stop, value)
        row = stop
    return fields


def composed_bug_form_fields(
    text: str, row_count: int
) -> tuple[dict[BugFieldPath, BugFormField], list[range]] | None:
    """Read ordinary YAML node positions when the standalone layout is insufficient."""
    try:
        yaml_module = importlib.import_module("yaml")
    except ImportError:
        return None
    scalar_rows: list[range] = []
    try:
        for event in yaml_module.parse(text, Loader=yaml_module.SafeLoader):
            if (
                getattr(event, "anchor", None) is not None
                or getattr(event, "tag", None) is not None
            ):
                # Shared or explicitly typed nodes cannot establish exclusive source ownership.
                return None
            if isinstance(event, yaml_module.ScalarEvent):
                start = event.start_mark.line
                end = event.end_mark
                if end.line > start:
                    scalar_rows.append(range(start, min(row_count, end.line + bool(end.column))))
        document = yaml_module.compose(text, Loader=yaml_module.SafeLoader)
    except yaml_module.YAMLError, RecursionError:
        return None
    if not isinstance(document, yaml_module.MappingNode):
        return None

    fields: dict[BugFieldPath, BugFormField] = {}
    pending: list[tuple[BugFieldPath, Any]] = [((), document)]
    string_tag = "tag:yaml.org,2002:str"
    while pending:
        parent, node = pending.pop()
        children: list[tuple[BugFieldPath, int, Any]] = []
        if isinstance(node, yaml_module.MappingNode):
            for key, child in node.value:
                if not isinstance(key, yaml_module.ScalarNode) or key.tag != string_tag:
                    return None
                children.append(((*parent, key.value), key.start_mark.line, child))
        elif isinstance(node, yaml_module.SequenceNode) and not node.flow_style:
            children.extend(
                ((*parent, child.start_mark.line), child.start_mark.line, child)
                for child in node.value
            )
        for path, start, child in children:
            if path in fields or not 0 <= start < row_count:
                return None
            end = child.end_mark
            stop = min(row_count, max(start + 1, end.line + bool(end.column)))
            value = ""
            if isinstance(child, yaml_module.ScalarNode):
                if child.style in {"|", ">"}:
                    value = child.style
                elif child.tag == string_tag:
                    value = child.value
            fields[path] = BugFormField(start, stop, value)
            pending.append((path, child))
    return fields, scalar_rows


def bug_form_source(
    text: str,
) -> tuple[list[str], list[str], dict[BugFieldPath, BugFormField], list[range]]:
    """Keep exact source rows while locating fields through either YAML reader."""
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u2028\u2029\ufeff]|\r(?!\n)", text):
        raise PlaceholderError(f"{BUG_FORM}: unsupported YAML source character or line break.")
    lines = text.splitlines(keepends=True)
    source = [line.rstrip("\r\n") for line in lines]
    try:
        fields = bug_form_fields(source)
    except RecursionError as error:
        raise PlaceholderError(f"{BUG_FORM}: cannot complete the standalone YAML read.") from error
    except PlaceholderError:
        composed = composed_bug_form_fields(text, len(source))
        if composed is None:
            raise
        fields, scalar_rows = composed
    else:
        # The simple reader only spans multiple rows for block scalars.
        scalar_rows = [
            range(field.start, field.stop)
            for field in fields.values()
            if field.stop > field.start + 1
        ]
    return lines, source, fields, scalar_rows


def bug_form_splice(lines: list[str], start: int, stop: int, replacement: str) -> None:
    """Replace only confirmed physical rows, preserving the final row's terminator."""
    ending = lines[start][len(lines[start].rstrip("\r\n")) :] or "\n"
    last_ending = lines[stop - 1][len(lines[stop - 1].rstrip("\r\n")) :]
    lines[start:stop] = [replacement.replace("\n", ending) + last_ending]


def bug_form_source_variants(block: str, context: ReplacementContext) -> tuple[str, ...]:
    """Return exact stock and repository-expanded text for this form's allowlist."""
    expanded = block
    for rule in build_replacement_rules(context):
        if BUG_FORM in rule.paths:
            expanded, _ = rule.replace(expanded)
    return (block, expanded) if block != expanded else (block,)


def is_legacy_bug_url_list(text: str, context: ReplacementContext) -> bool:
    """Keep legacy token-only replacement for a file consisting solely of URL fields."""
    return (
        not context.has_explicit_reporting_selection
        and context.issue_label_policy is None
        and all(
            re.fullmatch(r"url: https?://[^\s]+", line)
            for line in text.splitlines()
            if line.strip()
        )
    )


def bug_form_variant_rows(
    source: Sequence[str], field: BugFormField, variant: str, *, checkbox: bool
) -> tuple[str, ...]:
    """Project exact stock text into a verified YAML field's local indentation."""
    if checkbox:
        prefix = re.match(r"^[ ]*(?:- )?label: ", source[field.start])
        return (prefix[0] + variant.partition("label: ")[2],) if prefix else ()
    content = (row for row in source[field.start + 1 : field.stop] if row.strip(" "))
    indent = min((len(row) - len(row.lstrip(" ")) for row in content), default=None)
    if indent is None:
        return ()
    rows = variant.splitlines()
    stock_indent = len(rows[0]) - len(rows[0].lstrip(" "))
    return tuple(" " * indent + row[stock_indent:] if row else row for row in rows)


def replace_bug_report_notices(text: str, context: ReplacementContext) -> tuple[str, int]:
    """Replace exact source fragments only in their corresponding issue-form fields."""
    if is_legacy_bug_url_list(text, context):
        return text, 0
    lines, source, fields, _ = bug_form_source(text)
    first_body = min(
        (p[1] for p in fields if p[0] == "body" and len(p) > 1 and isinstance(p[1], int)),
        default=-1,
    )
    targets: dict[str, list[BugFormField]] = {
        "security notice": [],
        "security checkbox": [],
        "severity notice": [],
    }
    for path, form_field in fields.items():
        if len(path) < 4 or path[0] != "body" or not isinstance(path[1], int):
            continue
        tail = path[2:]
        item = path[:2]
        kind = fields.get((*item, "type"))
        item_id = fields.get((*item, "id"))
        if (
            kind
            and kind.value == "markdown"
            and tail == ("attributes", "value")
            and any(
                row.lstrip(" ") == "## Thank you for reporting a bug!"
                for row in source[form_field.start : form_field.stop]
            )
        ):
            targets["security notice"].append(form_field)
        if (
            kind
            and kind.value == "dropdown"
            and item_id
            and item_id.value == "severity"
            and tail == ("attributes", "description")
        ):
            targets["severity notice"].append(form_field)
        if (
            kind
            and kind.value == "checkboxes"
            and item_id
            and item_id.value == "pre_flight"
            and len(tail) == 4
            and tail[:2] == ("attributes", "options")
            and isinstance(tail[2], int)
            and tail[3] == "label"
        ):
            targets["security checkbox"].append(form_field)
    edits: list[tuple[int, int, str]] = []
    body = fields.get(("body",))
    if body and context.repository:
        cue = "# CUSTOMIZE: Replace `OWNER/REPO` in all security URLs with your actual org/repo."
        for row in range(body.start + 1, first_body):
            if source[row].lstrip(" ") == cue:
                replacement = source[row].replace("OWNER/REPO", context.repository)
                edits.append((row, row + 1, replacement))
    missing: list[str] = []
    for name, render in (
        ("security notice", bug_security_notice),
        ("severity notice", bug_severity_security_notice),
        ("security checkbox", bug_security_checkbox_label),
    ):
        variants = {
            variant
            for mode in ("both", "contact-only")
            for variant in bug_form_source_variants(
                render(replace(context, security_reporting_mode=mode)), context
            )
        }
        matches: list[tuple[int, int, tuple[str, ...]]] = []
        partial = False
        checkbox = name == "security checkbox"
        replacement = bug_form_source_variants(render(context), context)[-1]
        for candidate in targets[name]:
            if not checkbox and candidate.value not in BUG_BLOCK_SCALARS:
                continue
            rendered = bug_form_variant_rows(source, candidate, replacement, checkbox=checkbox)
            if not rendered:
                continue
            prefix = rendered[0].partition("(report those")[0]
            owned_lines: set[str] = set()
            owned_rows = {
                bug_form_variant_rows(source, candidate, variant, checkbox=checkbox)
                for variant in variants
            }
            previous_matches = len(matches)
            for rows in owned_rows:
                owned_lines.update(rows)
                for start in range(candidate.start, candidate.stop - len(rows) + 1):
                    if tuple(source[start : start + len(rows)]) == rows:
                        matches.append((start, start + len(rows), rendered))
            if len(matches) == previous_matches:
                partial |= any(
                    line and (line in owned_lines or line.startswith(prefix))
                    for line in source[candidate.start : candidate.stop]
                )
        if len(matches) > 1:
            raise PlaceholderError(f"{BUG_FORM}: multiple possible matches for {name}.")
        if partial and context.has_explicit_reporting_selection:
            raise PlaceholderError(
                f"{BUG_FORM}: cannot verify the complete {name} in its YAML field."
            )
        if partial or not matches:
            missing.append(name)
            continue
        start, stop, rendered = matches[0]
        if tuple(source[start:stop]) != rendered:
            edits.append((start, stop, "\n".join(rendered)))
    if missing:
        LOGGER.warning(
            "%s: Could not verify managed YAML text for %s. Existing text was preserved.",
            BUG_FORM,
            ", ".join(missing),
        )
    for start, stop, replacement in sorted(edits, reverse=True):
        bug_form_splice(lines, start, stop, replacement)
    return "".join(lines), len(edits)


def render_security_reporting_mode(
    file_texts: dict[str, str],
    context: ReplacementContext,
) -> tuple[tuple[ReplacementRecord, ...], tuple[int, int] | None, bool]:
    """Return reporting records, the owned span, and whether local Markdown was kept."""
    if context.security_reporting_mode is None and context.azure_devops is None:
        return (), None, False
    renderers: dict[str, tuple[Callable[[str, ReplacementContext], tuple[str, int]], ...]] = {}
    rule_name = (
        f"security reporting mode {context.security_reporting_mode}"
        if context.security_reporting_mode is not None
        else f"{context.host_provider} security reporting"
    )
    records: list[ReplacementRecord] = []
    security_span = None
    kept_local_section = False
    if "SECURITY.md" in file_texts:
        updated, security_span, kept_local_section = replace_security_reporting_section(
            file_texts["SECURITY.md"], context
        )
        if security_span is not None:
            file_texts["SECURITY.md"] = updated
            records.append(ReplacementRecord(path="SECURITY.md", rule_name=rule_name, count=1))
    if context.uses_github_surfaces and context.security_reporting_mode is not None:
        renderers[".github/ISSUE_TEMPLATE/config.yml"] = (replace_config_security_block,)
        renderers[BUG_FORM] = (replace_bug_report_notices,)
    for relative_path, path_renderers in renderers.items():
        if relative_path not in file_texts:
            continue
        text = file_texts[relative_path]
        replacement_count = 0
        for renderer in path_renderers:
            text, count = renderer(text, context)
            replacement_count += count
        if replacement_count:
            file_texts[relative_path] = text
            records.append(
                ReplacementRecord(
                    path=relative_path,
                    rule_name=rule_name,
                    count=replacement_count,
                )
            )
    return tuple(records), security_span, kept_local_section


def render_azure_devops_provider_neutral_docs(
    file_texts: dict[str, str],
    context: ReplacementContext,
) -> tuple[ReplacementRecord, ...]:
    """Render provider-neutral baseline docs for Azure-only adoption."""
    if context.host_provider != "azure-devops-services" or context.azure_devops is None:
        return ()
    relative_path = "CONTRIBUTING.md"
    if relative_path not in file_texts:
        return ()

    text, strategy_count = replace_contributing_placeholder_strategy_comment(
        file_texts[relative_path], context
    )
    text, clone_count = replace_contributing_clone_block(text, context)
    text, questions_count = replace_contributing_questions_block(text, context)
    if questions_count is None:
        LOGGER.warning(
            "%s: Azure DevOps Services could not render its issue-intake guidance because "
            "the required Questions or Issues? heading is missing.",
            relative_path,
        )
        questions_count = 0

    replacement_count = strategy_count + clone_count + questions_count
    if replacement_count == 0:
        return ()
    file_texts[relative_path] = text
    return (
        ReplacementRecord(
            path=relative_path,
            rule_name="azure devops provider-neutral docs",
            count=replacement_count,
        ),
    )


def markdown_link_text(value: str) -> str:
    """Escape Markdown link text delimiters in a generated link label."""
    return value.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")


def replace_azure_pr_template_service_links(
    text: str,
    context: ReplacementContext,
) -> tuple[str, int]:
    """Render Azure Repos PR template service destinations as Markdown links."""
    if context.azure_devops is None:
        return text, 0
    replacements = (
        (
            "- Project: AZURE_DEVOPS_PROJECT (AZURE_DEVOPS_PROJECT_URL)",
            (
                "- Project: "
                f"[{markdown_link_text(context.azure_devops.project)}]"
                f"({context.azure_devops.project_url})"
            ),
        ),
        (
            "- Repository: AZURE_DEVOPS_REPOSITORY (AZURE_DEVOPS_REPOSITORY_WEB_URL)",
            (
                "- Repository: "
                f"[{markdown_link_text(context.azure_devops.repository)}]"
                f"({context.azure_devops.repository_web_url})"
            ),
        ),
    )
    replacement_count = 0
    for placeholder, replacement in replacements:
        count = text.count(placeholder)
        if count:
            text = text.replace(placeholder, replacement)
            replacement_count += count
    return text, replacement_count


def render_azure_devops_pr_template(
    file_texts: dict[str, str],
    context: ReplacementContext,
) -> tuple[ReplacementRecord, ...]:
    """Render Azure Repos PR-template lines that need generated Markdown."""
    relative_path = ".azuredevops/pull_request_template.md"
    if context.azure_devops is None or relative_path not in file_texts:
        return ()
    text, count = replace_azure_pr_template_service_links(file_texts[relative_path], context)
    if count == 0:
        return ()
    file_texts[relative_path] = text
    return (
        ReplacementRecord(
            path=relative_path,
            rule_name="azure devops pr template links",
            count=count,
        ),
    )


def yaml_string(value: str) -> str:
    """Return a YAML-safe quoted scalar using JSON string syntax."""
    return json.dumps(value)


def collaboration_follow_up_comments(
    status: str,
    *,
    prefix: str = "",
) -> str:
    """Return comment lines describing an open _TODO-repo-init.md action."""
    comment_lines = [f"{prefix}# Follow-up: _TODO-repo-init.md dependent-file status remains open:"]
    comment_lines.extend(f"{prefix}#   {line}" for line in status.splitlines())
    return "\n".join(comment_lines) + "\n"


def issue_labels_for_policy(context: ReplacementContext) -> tuple[str, ...]:
    """Return the labels rendered for the selected issue-label policy."""
    if context.issue_label_policy in {"existing", "create-manual-follow-up"}:
        return DEFAULT_ISSUE_LABELS
    if context.issue_label_policy == "custom":
        assert context.issue_labels is not None
        return context.issue_labels
    return ()


def build_bug_report_label_block(context: ReplacementContext) -> str:
    """Build the top-level bug-report labels block for the selected policy."""
    policy = context.issue_label_policy
    if policy is None:
        return ""

    lines = [
        BUG_LABEL_HEADER,
        BUG_LABEL_POLICY_PREFIX + policy,
    ]
    if policy == "existing":
        lines.append("# These labels are expected to exist before this template is used.")
    elif policy == "create-manual-follow-up":
        assert context.collaboration_policy_follow_up_status is not None
        lines.append("# These labels are rendered before repository setup is complete.")
        lines.append(
            collaboration_follow_up_comments(context.collaboration_policy_follow_up_status).rstrip(
                "\n"
            )
        )
    elif policy == "omit":
        lines.append("# Labels intentionally omitted for downstream policy.")
        return "\n".join(lines) + "\n"
    elif policy == "custom":
        lines.append("# Custom labels were supplied by the downstream adoption policy.")
    else:
        raise AssertionError(f"Unhandled issue label policy: {policy}")

    lines.append("labels:")
    lines.extend(f"  - {yaml_string(label)}" for label in issue_labels_for_policy(context))
    return "\n".join(lines) + "\n"


BUG_LABEL_HEADER = "# CUSTOMIZE: Update these labels to match your repository's label taxonomy."
BUG_LABEL_POLICY_PREFIX = "# Template-sync issue-label policy: "
BUG_LABEL_FINGERPRINT_PREFIX = "# Template-sync issue-label block SHA-256: "
BUG_LABEL_DYNAMIC_POLICIES = frozenset({"custom", "create-manual-follow-up"})
BUG_LABEL_STOCK = (
    BUG_LABEL_HEADER + "\n"
    "# Ensure these labels exist in your repository or create them before using this template.\n"
    "# Common patterns include:\n"
    "#   - Type labels: bug, enhancement, documentation\n"
    "#   - Status labels: triage, confirmed, in-progress\n"
    "#   - Priority labels: priority:critical, priority:high, priority:medium, priority:low\n"
    "#   - Area labels: area:api, area:cli, area:docs\n"
    "labels:\n"
    "  - bug\n"
    "  # - triage  # ACTION ITEM: Uncomment after creating the `triage` label in your repository"
)


def fingerprint_bug_report_label_block(block: str) -> str:
    """Record the generated label block's exact logical rows for later changes."""
    header, policy, body = block.split("\n", 2)
    digest = sha256(block.encode("utf-8")).hexdigest()
    return f"{header}\n{policy}\n{BUG_LABEL_FINGERPRINT_PREFIX}{digest}\n{body}"


def replace_bug_report_label_block(text: str, context: ReplacementContext) -> tuple[str, int]:
    """Verify the complete managed labels source without consuming its neighbors."""
    lines, source, fields, scalar_rows = bug_form_source(text)
    starts = [
        row
        for row, line in enumerate(source)
        if line == BUG_LABEL_HEADER and not any(row in span for span in scalar_rows)
    ]
    if not starts:
        LOGGER.warning("%s: required issue-label policy section was not found.", BUG_FORM)
        return text, 0
    if len(starts) != 1:
        raise PlaceholderError(f"{BUG_FORM}: multiple issue-label section headers.")
    start = starts[0]
    labels = fields.get(("labels",))
    labels_start = labels.start if labels else None
    label_fields = [field for path, field in fields.items() if path[0] == "labels"]
    variants = [BUG_LABEL_STOCK]
    fingerprint_row = start + 2
    if (
        labels is not None
        and labels.start > fingerprint_row
        and source[labels.start] == "labels:"
        and source[start + 1].removeprefix(BUG_LABEL_POLICY_PREFIX) in BUG_LABEL_DYNAMIC_POLICIES
        and source[start + 1].startswith(BUG_LABEL_POLICY_PREFIX)
        and source[fingerprint_row].startswith(BUG_LABEL_FINGERPRINT_PREFIX)
    ):
        stop = max(field.start for field in label_fields) + 1
        block = "\n".join(source[start:fingerprint_row] + source[fingerprint_row + 1 : stop])
        fingerprinted = fingerprint_bug_report_label_block(block)
        if fingerprinted.splitlines() == source[start:stop]:
            variants.append(fingerprinted)
    for policy in ISSUE_LABEL_POLICIES:
        if policy == "custom" and not context.issue_labels:
            continue
        if (
            policy == "create-manual-follow-up"
            and not context.collaboration_policy_follow_up_status
        ):
            continue
        block = build_bug_report_label_block(replace(context, issue_label_policy=policy)).rstrip(
            "\n"
        )
        variants.extend(bug_form_source_variants(block, context))
    for variant in variants:
        rows = variant.splitlines()
        stop = start + len(rows)
        if source[start:stop] != rows:
            continue
        expected_labels_start = start + rows.index("labels:") if "labels:" in rows else None
        if expected_labels_start is None:
            following = next(
                (
                    row
                    for row in range(stop, len(source))
                    if source[row].strip() and not source[row].lstrip(" \t").startswith("#")
                ),
                None,
            )
            if (
                following is not None
                and source[following] != "..."
                and not any(
                    len(path) == 1 and field.start == following for path, field in fields.items()
                )
            ):
                break
        if (
            expected_labels_start == labels_start
            and not any(span.start < stop and start < span.stop for span in scalar_rows)
            and all(start <= field.start < stop for field in label_fields)
        ):
            replacement = bug_form_source_variants(build_bug_report_label_block(context), context)[
                -1
            ].removesuffix("\n")
            if context.issue_label_policy in BUG_LABEL_DYNAMIC_POLICIES:
                replacement = fingerprint_bug_report_label_block(replacement)
            replacement_rows = replacement.splitlines()
            if rows == replacement_rows:
                return text, 0
            bug_form_splice(lines, start, stop, replacement)
            rendered = "".join(lines)
            if expected_labels_start is None and "labels:" in replacement_rows:
                try:
                    _, _, restored_fields, _ = bug_form_source(rendered)
                except PlaceholderError as error:
                    raise PlaceholderError(
                        f"{BUG_FORM}: cannot restore the issue-label block at the YAML root."
                    ) from error
                restored_labels = restored_fields.get(("labels",))
                restored_row = start + replacement_rows.index("labels:")
                if restored_labels is None or restored_labels.start != restored_row:
                    raise PlaceholderError(
                        f"{BUG_FORM}: cannot verify the restored issue-label block at the YAML root."
                    )
            return rendered, 1
        break
    names = sorted(
        {str(key) for path in fields if path[0] == "labels" for key in path if isinstance(key, str)}
    )
    raise PlaceholderError(
        f"{BUG_FORM}: cannot verify ownership of the issue-label block and YAML fields "
        f"{', '.join(names) or 'labels'}. Compare with the stock form or previous policy output; "
        "keep any local edits when restoring the managed block, or update the labels manually."
    )


CONFIG_SECTION_RULE = (
    "  # ============================================================================="
)

CONFIG_DISCUSSIONS_TITLE = "  # DISCUSSIONS LINK (OPTIONAL)"

CONFIG_DISCUSSIONS_POLICY = "  # Template-sync Discussions policy: "
CONFIG_DISCUSSIONS_FOLLOW_UP = (
    "  # Follow-up: _TODO-repo-init.md dependent-file status remains open:"
)
CONFIG_DISCUSSIONS_STATUS_FINGERPRINT = "  # Template-sync Discussions follow-up SHA-256: "

CONFIG_DISCUSSIONS_TEMPLATE_NOTES = (
    "  # Trade-off notes on Discussions link:\n"
    "  # - Kept commented out by default because many downstream repos don't enable Discussions.\n"
    "  # - If you know most downstream repos will enable Discussions, you can uncomment by default.\n"
    "  # - Enabling this redirects support questions away from issues, which improves triage.\n"
    "  #\n"
    "  # HOW TO ENABLE DISCUSSIONS:\n"
    "  # 1. Go to your repository Settings > General > Features\n"
    '  # 2. Check the "Discussions" checkbox to enable the feature\n'
    "  #    See: https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/enabling-features-for-your-repository/enabling-or-disabling-github-discussions-for-a-repository\n"
    "  # 3. Uncomment the block below\n"
    "  # 4. Replace `OWNER/REPO` with your actual organization and repository name\n"
    "  # 5. Test the link in the issue template chooser to verify it works\n"
    "  #\n"
    "  # CUSTOMIZE: Uncomment the following block if your repository uses GitHub\n"
    "  # Discussions for Q&A.\n"
    "  # ============================================================================="
)

CONFIG_DISCUSSIONS_TEMPLATE_EXAMPLE = (
    "  # - name: 💬 Questions & Discussions\n"
    "  #   url: https://github.com/OWNER/REPO/discussions\n"
    "  #   about: Ask questions and discuss ideas (not for bug reports)"
)

CONFIG_DISCUSSIONS_SHORT_EXAMPLE = (
    "  # CUSTOMIZE: Uncomment to enable Discussions.\n"
    "  # - name: Questions & Discussions\n"
    "  #   url: https://github.com/OWNER/REPO/discussions"
)

CONFIG_SUPPORT_TEMPLATE = (
    "  # =============================================================================\n"
    "  # SUPPORT / FAQ LINK (OPTIONAL)\n"
    "  # =============================================================================\n"
    "  # Use this link if your repository does NOT enable GitHub Discussions but you\n"
    "  # want to redirect support questions away from issues.\n"
    "  #\n"
    "  # ACTION ITEM: If you don't enable Discussions (see above), consider:\n"
    '  # 1. Adding a "## Support" section to your README.md\n'
    "  # 2. Uncommenting and updating the URL below to point to that section\n"
    "  #\n"
    "  # The URL assumes your README has a #support anchor. Update the URL if your\n"
    "  # support section has a different anchor or is in a different location.\n"
    "  # =============================================================================\n"
    "  # - name: ❓ Support / FAQ\n"
    "  #   url: https://github.com/OWNER/REPO#support\n"
    "  #   about: Common questions, FAQs, and support guidance"
)

CONFIG_SUPPORT_SHORT_EXAMPLE = (
    "  # =============================================================================\n"
    "  # SUPPORT / FAQ LINK (OPTIONAL)\n"
    "  # =============================================================================\n"
    "  # - name: Support / FAQ\n"
    "  #   url: https://github.com/OWNER/REPO#support"
)

CONFIG_DISCUSSIONS_ENTRY = (
    "  - name: Questions & Discussions\n"
    "    url: https://github.com/OWNER/REPO/discussions\n"
    "    about: Ask questions and discuss ideas (not for bug reports)"
)

CONFIG_CONTRIBUTING_NOTES = (
    "  # CUSTOMIZE: Update the URL below by replacing `OWNER/REPO` with your org/repo name.\n"
    "  # NOTE: blob/HEAD is used instead of blob/main to support repos with non-main default branches."
)
CONFIG_CONTRIBUTING_ENTRY = (
    "  - name: 📝 Contributing Guide\n"
    "    url: https://github.com/OWNER/REPO/blob/HEAD/CONTRIBUTING.md\n"
    "    about: Read the contributing guide before opening an issue"
)
CONFIG_OWNER_REPO_NOTICE = (
    "# You MUST replace OWNER/REPO with your actual org/repo or links will 404."
)


def build_config_discussions_block(context: ReplacementContext) -> str:
    """Build the issue-template contact-link Discussions block for the selected policy."""
    policy = context.discussions_policy
    if policy is None:
        return ""

    lines = [
        CONFIG_SECTION_RULE,
        CONFIG_DISCUSSIONS_TITLE,
        CONFIG_SECTION_RULE,
        f"{CONFIG_DISCUSSIONS_POLICY}{policy}.",
    ]
    renders_link = policy in {"enabled", "deferred-planned-render"}
    if policy in DISCUSSIONS_FOLLOW_UP_POLICIES:
        assert context.collaboration_policy_follow_up_status is not None
        notes = collaboration_follow_up_comments(
            context.collaboration_policy_follow_up_status, prefix="  "
        ).removesuffix("\n")
        notes = config_link_source_variants(notes, context)[-1]
        lines.extend((notes, discussions_status_fingerprint(notes)))
    if policy == "disabled":
        lines.append("  # GitHub Discussions contact link intentionally omitted.")
    elif policy == "deferred-not-rendered":
        lines.append("  # GitHub Discussions contact link deferred and not rendered.")
    elif policy not in {"enabled", "deferred-planned-render"}:
        raise AssertionError(f"Unhandled Discussions policy: {policy}")
    if renders_link:
        lines.extend(CONFIG_DISCUSSIONS_ENTRY.splitlines())
    return "\n".join(lines) + "\n"


def match_config_source(
    source: Sequence[str],
    layout: ConfigContactList,
    start: int,
    block: str,
    context: ReplacementContext,
) -> int | None:
    """Match known physical rows inside the actual contact list."""
    for variant in config_link_source_variants(block, context):
        rows = variant.splitlines()
        stop = start + len(rows)
        if (
            stop <= layout.end_row
            and not layout.multiline_rows.intersection(range(start, stop))
            and source[start:stop] == rows
        ):
            return stop
    return None


def config_managed_token_rows(text: str, context: ReplacementContext) -> set[int]:
    """Locate stock placeholder occurrences in a chooser undergoing a selected rewrite."""
    source = [line.rstrip("\r\n") for line in text.splitlines(keepends=True)]
    owned: set[int] = set()
    banner = "# ============================================================================="
    opening = (
        "# IMPORTANT: contact_links URLs MUST be absolute URLs (relative paths do not work).",
        CONFIG_OWNER_REPO_NOTICE,
    )
    if source[:3] == [banner, "# ISSUE TEMPLATE CONFIG", banner]:
        for row, text_row in enumerate(source[:-1]):
            if not text_row.startswith("#"):
                break
            if tuple(source[row : row + 2]) == opening:
                owned.add(row + 1)

    blocks = (
        CONFIG_CONTRIBUTING_NOTES,
        CONFIG_SECURITY_HEADER,
        CONFIG_DISCUSSIONS_TEMPLATE_NOTES,
        CONFIG_DISCUSSIONS_TEMPLATE_EXAMPLE,
        CONFIG_DISCUSSIONS_SHORT_EXAMPLE,
        CONFIG_SUPPORT_TEMPLATE,
        CONFIG_SUPPORT_SHORT_EXAMPLE,
    )
    entries = {
        tuple(block.splitlines()[-3:])
        for block in (
            CONFIG_CONTRIBUTING_ENTRY,
            CONFIG_SECURITY_CURRENT,
            *CONFIG_SECURITY_LEGACY,
            CONFIG_DISCUSSIONS_ENTRY,
            CONFIG_DISCUSSIONS_ENTRY.replace(
                "Questions & Discussions", "💬 Questions & Discussions"
            ),
        )
    }
    entries.add(
        tuple(row.replace("  # ", "  ", 1) for row in CONFIG_SUPPORT_TEMPLATE.splitlines()[-3:])
    )
    stock_token_rows = {
        row for block in blocks for row in block.splitlines() if "OWNER/REPO" in row
    }
    stock_token_rows.update(entry[1] for entry in entries)
    if not stock_token_rows.intersection(source):
        return owned

    _, layout = config_contact_list(text, source)
    if layout is None:
        return owned
    for row in range(layout.first_row, layout.end_row):
        for block in blocks:
            if source[row] != block.split("\n", 1)[0]:
                continue
            stop = match_config_source(source, layout, row, block, context)
            if stop is not None:
                owned.update(
                    index for index in range(row, stop) if source[index] in stock_token_rows
                )
    for row, fields in layout.fields_by_row.items():
        expected_fields = (("name", row), ("url", row + 1), ("about", row + 2))
        if (
            tuple(fields[:3]) != expected_fields
            or tuple(source[row : row + 3]) not in entries
            or layout.multiline_rows.intersection(range(row, row + 3))
        ):
            continue
        duplicate = sorted({key for key, _ in fields[3:] if key in {"name", "url", "about"}})
        if duplicate:
            raise PlaceholderError(
                f"{ISSUE_CHOOSER_CONFIG}: ambiguous managed contact fields {', '.join(duplicate)}."
            )
        owned.add(row + 1)
    return owned


def replace_config_token_rows(
    text: str, rule: ReplacementRule, owned_rows: set[int]
) -> tuple[str, int]:
    """Apply an existing token rule without traversing adopter-owned chooser text."""
    lines = text.splitlines(keepends=True)
    count = 0
    for row in owned_rows:
        lines[row], changes = rule.replace(lines[row])
        count += changes
    return "".join(lines), count


def discussions_status_fingerprint(notes: str) -> str:
    """Describe the exact generated status prior to any later adopter edits."""
    return CONFIG_DISCUSSIONS_STATUS_FINGERPRINT + sha256(notes.encode("utf-8")).hexdigest()


def config_discussions_follow_up_end(
    source: Sequence[str], layout: ConfigContactList, start: int, context: ReplacementContext
) -> int:
    """Confirm the generated follow-up without consuming user notes below it."""
    if start >= layout.end_row or source[start] != CONFIG_DISCUSSIONS_FOLLOW_UP:
        return start
    stop = start + 1
    while stop < layout.end_row and source[stop].startswith("  #   "):
        stop += 1
    if stop < layout.end_row and source[stop].startswith(CONFIG_DISCUSSIONS_STATUS_FINGERPRINT):
        old_notes = "\n".join(source[start:stop])
        if source[stop] == discussions_status_fingerprint(old_notes):
            return stop + 1
    elif context.collaboration_policy_follow_up_status is not None:
        expected = collaboration_follow_up_comments(
            context.collaboration_policy_follow_up_status, prefix="  "
        )
        known = match_config_source(source, layout, start, expected, context)
        if known is not None:
            return known
    raise PlaceholderError(
        f"{ISSUE_CHOOSER_CONFIG}: cannot verify the previous Discussions follow-up "
        f"beginning on line {start + 1}."
    )


def config_discussions_notes_end(
    source: Sequence[str], layout: ConfigContactList, start: int, context: ReplacementContext
) -> int:
    """Find the end of expected template notes or an earlier renderer's policy notes."""
    if start >= layout.end_row:
        return start

    template_end = match_config_source(
        source, layout, start, CONFIG_DISCUSSIONS_TEMPLATE_NOTES, context
    )
    if template_end is not None:
        return (
            match_config_source(
                source, layout, template_end, CONFIG_DISCUSSIONS_TEMPLATE_EXAMPLE, context
            )
            or template_end
        )
    short_end = match_config_source(
        source, layout, start, CONFIG_DISCUSSIONS_SHORT_EXAMPLE, context
    )
    if short_end is not None:
        return short_end

    policy_row = source[start]
    if not policy_row.startswith(CONFIG_DISCUSSIONS_POLICY) or start in layout.multiline_rows:
        return start
    policy = policy_row.removeprefix(CONFIG_DISCUSSIONS_POLICY).removesuffix(".")
    if policy not in DISCUSSIONS_POLICIES or not policy_row.endswith("."):
        return start
    stop = start + 1
    if policy in DISCUSSIONS_FOLLOW_UP_POLICIES:
        stop = config_discussions_follow_up_end(source, layout, stop, context)
    if stop < layout.end_row and source[stop] in {
        "  # GitHub Discussions contact link intentionally omitted.",
        "  # GitHub Discussions contact link deferred and not rendered.",
    }:
        stop += 1
    return stop


def config_discussions_entries(
    source: Sequence[str], layout: ConfigContactList, start: int, context: ReplacementContext
) -> list[tuple[int, int]]:
    """Find complete Discussions entries without consuming other entries or comments."""
    manual = CONFIG_DISCUSSIONS_ENTRY.replace(
        "Questions & Discussions", "💬 Questions & Discussions"
    )
    links = (CONFIG_DISCUSSIONS_ENTRY, manual)
    names = {link.splitlines()[0]: link for link in links}
    entries: list[tuple[int, int]] = []
    stop = start
    while stop < layout.end_row:
        line = source[stop]
        if line == CONFIG_SECTION_RULE and stop not in layout.multiline_rows:
            break
        if stop in layout.multiline_rows or line not in names or stop not in layout.fields_by_row:
            stop += 1
            continue
        fields = layout.fields_by_row[stop]
        match = match_config_source(source, layout, stop, names[source[stop]], context)
        expected = (("name", stop), ("url", stop + 1), ("about", stop + 2))
        if match is None or tuple(fields) != expected:
            extra = layout.unknown_fields_by_row.get(stop)
            if extra is None:
                extra = tuple(key for key, _ in fields if key not in {"name", "url", "about"})
            details = ", ".join(extra) if extra else "name, url, or about"
            raise PlaceholderError(
                f"{ISSUE_CHOOSER_CONFIG}: cannot replace the customized Discussions entry "
                f"on line {stop + 1} without altering {details}."
            )
        entries.append((stop, match))
        stop = match
    return entries


def replace_config_discussions_block(
    text: str,
    context: ReplacementContext,
) -> tuple[str, int]:
    """Render the owned Discussions section and keep other chooser text in place."""
    text = normalize_empty_config_contacts(text, restore=True)
    lines = text.splitlines(keepends=True)
    source = [line.rstrip("\r\n") for line in lines]
    headings = (CONFIG_DISCUSSIONS_TITLE, "  # DISCUSSIONS LINK CONFIGURATION")
    has_heading = any(heading in source for heading in headings)
    declared, layout = config_contact_list(text, source) if has_heading else (False, None)
    starts = (
        [
            row
            for row in range(layout.first_row, layout.end_row - 2)
            if source[row] == CONFIG_SECTION_RULE
            and source[row + 1] in headings
            and source[row + 2] == CONFIG_SECTION_RULE
            and not layout.multiline_rows.intersection(range(row, row + 3))
        ]
        if layout is not None
        else []
    )
    if not starts or layout is None:
        warning = "%s: required Discussions contact-link section was not found."
        if declared and layout is None:
            warning = "%s: cannot verify the Discussions contact-link section inside a writable contact_links list."
        LOGGER.warning(warning, ISSUE_CHOOSER_CONFIG)
        return text, 0
    if len(starts) != 1:
        raise PlaceholderError(f"{ISSUE_CHOOSER_CONFIG}: multiple Discussions section headers.")

    start = starts[0]
    body = start + 3
    notes_end = config_discussions_notes_end(source, layout, body, context)
    entries = config_discussions_entries(source, layout, notes_end, context)
    if notes_end == body and not entries and body < layout.end_row and source[body].strip():
        raise PlaceholderError(
            f"{ISSUE_CHOOSER_CONFIG}: cannot confirm ownership of the Discussions section "
            f"at line {body + 1}."
        )

    # The policy supersedes the stock inactive Support example. Only the full
    # joint template can establish ownership of the separator before it.
    support = []
    for row in range(notes_end, layout.end_row):
        if source[row] != CONFIG_SECTION_RULE:
            continue
        for block in (CONFIG_SUPPORT_TEMPLATE, CONFIG_SUPPORT_SHORT_EXAMPLE):
            end = match_config_source(source, layout, row, block, context)
            if end is not None:
                support.append((row, end))
                break
    if len(support) > 1:
        raise PlaceholderError(f"{ISSUE_CHOOSER_CONFIG}: multiple stock Support link examples.")
    if support and source[start + 1] == CONFIG_DISCUSSIONS_TITLE:
        support_start, support_end = support[0]
        activated = CONFIG_DISCUSSIONS_ENTRY.replace(
            "Questions & Discussions", "💬 Questions & Discussions"
        )
        activated_variants = config_link_source_variants(activated, context)
        for example in (CONFIG_DISCUSSIONS_TEMPLATE_EXAMPLE, *activated_variants):
            joint = "\n".join(
                (CONFIG_DISCUSSIONS_TEMPLATE_NOTES, example, "", CONFIG_SUPPORT_TEMPLATE)
            )
            if match_config_source(source, layout, body, joint, context) == support_end:
                support[0] = (support_start - 1, support_end)
                break
    for left, right in sorted(entries + support, reverse=True):
        del lines[left:right]

    line_ending = lines[start][len(source[start]) :] or "\n"
    replacement = config_link_source_variants(build_config_discussions_block(context), context)[-1]
    lines[start:notes_end] = [replacement.replace("\n", line_ending)]
    if start == len(lines) - 1 and not text.endswith(("\r", "\n")):
        lines[start] = lines[start].removesuffix(line_ending)
    result = "".join(lines)
    return result, int(result != text)


def render_collaboration_policy(
    file_texts: dict[str, str],
    context: ReplacementContext,
) -> tuple[ReplacementRecord, ...]:
    """Render issue-template collaboration policies."""
    if not context.has_collaboration_policy:
        return ()
    renderers: dict[str, tuple[Callable[[str, ReplacementContext], tuple[str, int]], ...]] = {}
    if context.issue_label_policy is not None:
        renderers[".github/ISSUE_TEMPLATE/bug_report.yml"] = (replace_bug_report_label_block,)
    if context.discussions_policy is not None:
        renderers[".github/ISSUE_TEMPLATE/config.yml"] = (replace_config_discussions_block,)

    records: list[ReplacementRecord] = []
    for relative_path, path_renderers in renderers.items():
        if relative_path not in file_texts:
            continue
        text = file_texts[relative_path]
        replacement_count = 0
        for renderer in path_renderers:
            text, count = renderer(text, context)
            replacement_count += count
        if replacement_count:
            file_texts[relative_path] = text
            records.append(
                ReplacementRecord(
                    path=relative_path,
                    rule_name="collaboration policy",
                    count=replacement_count,
                )
            )
    return tuple(records)


def render_conduct_contact_sentence(
    file_texts: dict[str, str],
    context: ReplacementContext,
) -> tuple[ReplacementRecord, ...]:
    """Replace the Code of Conduct contact sentence when a sentence override is supplied."""
    if context.conduct_contact_sentence is None or "CODE_OF_CONDUCT.md" not in file_texts:
        return ()
    text = file_texts["CODE_OF_CONDUCT.md"]
    updated_text, count = replace_literal(
        CONDUCT_CONTACT_SENTENCE_PLACEHOLDER,
        context.conduct_contact_sentence,
    )(text)
    if count == 0:
        return ()
    file_texts["CODE_OF_CONDUCT.md"] = updated_text
    return (
        ReplacementRecord(
            path="CODE_OF_CONDUCT.md",
            rule_name="code of conduct contact sentence",
            count=count,
        ),
    )


def load_json_object_from_text(text: str, display_path: str) -> dict[str, Any]:
    """Parse a JSON object from an already-read UTF-8 file body."""
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as error:
        raise PlaceholderError(f"{display_path}: invalid JSON ({error}).") from error
    if not isinstance(parsed, dict):
        raise PlaceholderError(f"{display_path}: expected a JSON object.")
    return cast(StructuredObject, parsed)


def dump_json_object(document: dict[str, Any]) -> str:
    """Serialize a JSON object with stable repository formatting."""
    return json.dumps(document, indent=2) + "\n"


def set_json_field(
    document: dict[str, Any],
    field_name: str,
    value: Any,
) -> int:
    """Set a JSON field and return whether it changed."""
    if document.get(field_name) == value:
        return 0
    document[field_name] = value
    return 1


def package_json_updates(context: ReplacementContext) -> dict[str, Any]:
    """Return requested package.json metadata field updates."""
    updates: dict[str, Any] = {}
    if context.package_name is not None:
        updates["name"] = context.package_name
    if context.package_version is not None:
        updates["version"] = context.package_version
    if context.package_description is not None:
        updates["description"] = context.package_description
    if context.package_keywords is not None:
        updates["keywords"] = list(context.package_keywords)
    if context.package_author is not None:
        updates["author"] = context.package_author
    return updates


def update_package_json_metadata(
    file_texts: dict[str, str],
    context: ReplacementContext,
) -> tuple[ReplacementRecord, ...]:
    """Apply requested package metadata to package.json."""
    if "package.json" not in file_texts:
        return ()
    updates = package_json_updates(context)
    if not updates:
        return ()
    document = load_json_object_from_text(file_texts["package.json"], "package.json")
    change_count = 0
    for field_name, value in updates.items():
        change_count += set_json_field(document, field_name, value)
    if change_count == 0:
        return ()
    file_texts["package.json"] = dump_json_object(document)
    return (
        ReplacementRecord(
            path="package.json",
            rule_name="package metadata",
            count=change_count,
        ),
    )


def root_package_lock_mapping(document: dict[str, Any]) -> dict[str, Any]:
    """Return the root package-lock packages[''] object."""
    packages = document.get("packages")
    if not isinstance(packages, dict):
        lockfile_version = document.get("lockfileVersion")
        version_note = (
            f" (found lockfileVersion {lockfile_version!r})" if lockfile_version is not None else ""
        )
        raise PlaceholderError(
            f'package-lock.json has no top-level "packages" object{version_note}. '
            "Deterministic root-identity updates require an npm lockfileVersion 2 or 3 "
            "lockfile. Regenerate it with a modern npm (for example, "
            "`npm install --package-lock-only`), or omit package-lock.json from the "
            "adopted files so only package.json receives the identity update."
        )
    root_package = cast(dict[Any, Any], packages).get("")
    if not isinstance(root_package, dict):
        raise PlaceholderError(
            'package-lock.json has no root packages[""] entry, so its root identity '
            "cannot be updated deterministically. Regenerate the lockfile with "
            "`npm install --package-lock-only`, or omit package-lock.json from the "
            "adopted files so only package.json receives the identity update."
        )
    return cast(StructuredObject, root_package)


def update_package_lock_identity(
    file_texts: dict[str, str],
    context: ReplacementContext,
) -> tuple[ReplacementRecord, ...]:
    """Apply requested root identity metadata to package-lock.json."""
    if "package-lock.json" not in file_texts:
        return ()
    if context.package_name is None and context.package_version is None:
        return ()
    document = load_json_object_from_text(file_texts["package-lock.json"], "package-lock.json")
    root_package = root_package_lock_mapping(document)
    change_count = 0
    if context.package_name is not None:
        change_count += set_json_field(document, "name", context.package_name)
        change_count += set_json_field(root_package, "name", context.package_name)
    if context.package_version is not None:
        change_count += set_json_field(document, "version", context.package_version)
        change_count += set_json_field(root_package, "version", context.package_version)
    if change_count == 0:
        return ()
    file_texts["package-lock.json"] = dump_json_object(document)
    return (
        ReplacementRecord(
            path="package-lock.json",
            rule_name="package-lock root identity",
            count=change_count,
        ),
    )


def render_package_metadata(
    file_texts: dict[str, str],
    context: ReplacementContext,
) -> tuple[ReplacementRecord, ...]:
    """Render package metadata and deterministic root package-lock identity fields."""
    records: list[ReplacementRecord] = []
    if not context.has_package_metadata:
        return ()
    records.extend(update_package_json_metadata(file_texts, context))
    records.extend(update_package_lock_identity(file_texts, context))
    return tuple(records)


def validate_context_against_retained_files(
    file_texts: dict[str, str],
    context: ReplacementContext,
) -> None:
    """Validate placeholder values that depend on retained file presence."""
    code_of_conduct = file_texts.get("CODE_OF_CONDUCT.md")
    if (
        code_of_conduct is not None
        and "[INSERT CONTACT METHOD]" in code_of_conduct
        and context.conduct_contact is None
        and context.conduct_contact_sentence is None
    ):
        raise PlaceholderError(
            "CODE_OF_CONDUCT.md contains [INSERT CONTACT METHOD]; provide "
            "--conduct-contact or --conduct-contact-sentence when --security-contact "
            "is omitted."
        )


def build_replacement_rules(context: ReplacementContext) -> tuple[ReplacementRule, ...]:
    """Build the concrete allowlist of approved replacements."""
    rules: list[ReplacementRule] = []
    if context.uses_github_surfaces and context.repository is not None:
        for suffix in sorted(APPROVED_GITHUB_URL_SUFFIXES, key=len, reverse=True):
            placeholder = f"https://github.com/OWNER/REPO{suffix}"
            replacement = f"https://{context.github_host}/{context.repository}{suffix}"
            rules.append(
                ReplacementRule(
                    name=f"github url {suffix or '/'}",
                    placeholder=placeholder,
                    replacement=replacement,
                    paths=GITHUB_URL_TOKEN_PATHS,
                    replace=replace_url_pattern(placeholder, replacement),
                )
            )

    if context.azure_devops is not None:
        for name, placeholder, attribute_name in sorted(
            AZURE_DEVOPS_TOKEN_REPLACEMENT_SPECS,
            key=lambda spec: len(spec[1]),
            reverse=True,
        ):
            replacement = getattr(context.azure_devops, attribute_name)
            rules.append(
                ReplacementRule(
                    name=name,
                    placeholder=placeholder,
                    replacement=replacement,
                    paths=AZURE_DEVOPS_URL_TOKEN_PATHS,
                    replace=replace_literal(placeholder, replacement),
                )
            )

    for name, placeholder, paths, attribute_name in TOKEN_REPLACEMENT_SPECS:
        raw_replacement = getattr(context, attribute_name)
        if raw_replacement is None:
            continue
        if not isinstance(raw_replacement, str):
            raise TypeError(f"Unexpected non-string replacement for {attribute_name}.")
        replacement = raw_replacement
        replace = (
            replace_owner_repo_token(replacement)
            if placeholder == "OWNER/REPO"
            else replace_literal(placeholder, replacement)
        )
        rules.append(
            ReplacementRule(
                name=name,
                placeholder=placeholder,
                replacement=replacement,
                paths=paths,
                replace=replace,
            )
        )
    return tuple(rules)


def replace_placeholders(
    repo_root: Path,
    context: ReplacementContext,
    dry_run: bool = False,
) -> tuple[ReplacementRecord, ...]:
    """Replace approved placeholders in allowlisted files."""
    records: list[ReplacementRecord] = []
    rules = build_replacement_rules(context)
    files_by_path: dict[str, tuple[Path, str]] = {}

    def replacement_input(relative_path: str) -> Path:
        """Check each selected fixed input before its first resolution or read."""
        check_fixed_input_spelling(repo_root, relative_path)
        return resolve_repo_path(repo_root, relative_path)

    for relative_path in GITHUB_URL_TOKEN_PATHS:
        files_by_path[relative_path] = (
            replacement_input(relative_path),
            relative_path,
        )
    for _name, _placeholder, paths, _attribute_name in TOKEN_REPLACEMENT_SPECS:
        for relative_path in paths:
            files_by_path[relative_path] = (
                replacement_input(relative_path),
                relative_path,
            )
    if context.has_package_metadata:
        for relative_path in PACKAGE_METADATA_PATHS:
            files_by_path[relative_path] = (
                replacement_input(relative_path),
                relative_path,
            )
    if context.has_collaboration_policy:
        for relative_path in (
            ".github/ISSUE_TEMPLATE/config.yml",
            ".github/ISSUE_TEMPLATE/bug_report.yml",
        ):
            files_by_path[relative_path] = (
                replacement_input(relative_path),
                relative_path,
            )
    if context.azure_devops is not None:
        for relative_path in AZURE_DEVOPS_URL_TOKEN_PATHS:
            files_by_path[relative_path] = (
                replacement_input(relative_path),
                relative_path,
            )
    if context.host_provider == "azure-devops-services":
        files_by_path["CONTRIBUTING.md"] = (
            replacement_input("CONTRIBUTING.md"),
            "CONTRIBUTING.md",
        )
    for rule in rules:
        for relative_path in rule.paths:
            files_by_path[relative_path] = (
                replacement_input(relative_path),
                relative_path,
            )

    file_texts: dict[str, str] = {}
    for relative_path, (path, display_path) in files_by_path.items():
        if not path.exists():
            continue
        if not path.is_file():
            raise PlaceholderError(f"{display_path}: expected a regular file.")
        file_texts[relative_path] = read_text(path, display_path)

    validate_context_against_retained_files(file_texts, context)
    records.extend(render_conduct_contact_sentence(file_texts, context))
    rendered_security, security_span, kept_local_security = render_security_reporting_mode(
        file_texts, context
    )
    records.extend(rendered_security)
    records.extend(render_azure_devops_provider_neutral_docs(file_texts, context))
    records.extend(render_azure_devops_pr_template(file_texts, context))
    records.extend(render_collaboration_policy(file_texts, context))
    records.extend(render_package_metadata(file_texts, context))

    chooser_token_rows: set[int] | None = None
    chooser_text = file_texts.get(ISSUE_CHOOSER_CONFIG)
    if (
        context.uses_github_surfaces
        and chooser_text is not None
        and (
            context.has_explicit_reporting_selection
            or context.discussions_policy is not None
            # A legacy contact-mode run still edits the chooser's structured file.
            or re.search(r"\bcontact_links['\"]?\s*:", chooser_text) is not None
        )
        and any(ISSUE_CHOOSER_CONFIG in rule.paths for rule in rules)
    ):
        chooser_token_rows = config_managed_token_rows(chooser_text, context)

    for rule in rules:
        for relative_path in rule.paths:
            if relative_path not in file_texts:
                continue
            text = file_texts[relative_path]
            if (
                relative_path == BUG_FORM
                and (
                    context.security_reporting_mode is not None
                    or context.issue_label_policy is not None
                )
                and not is_legacy_bug_url_list(text, context)
            ):
                # Managed issue form renderers already expanded their own repository tokens.
                continue
            if (
                relative_path == "SECURITY.md"
                and security_span is None
                and (context.has_explicit_reporting_selection or kept_local_security)
            ):
                continue
            if relative_path == "SECURITY.md" and security_span is not None:
                start, end = security_span
                body, count = rule.replace(text[start:end])
                updated_text = text[:start] + body + text[end:]
                security_span = start, start + len(body)
            elif relative_path == ISSUE_CHOOSER_CONFIG and chooser_token_rows is not None:
                updated_text, count = replace_config_token_rows(text, rule, chooser_token_rows)
            else:
                updated_text, count = rule.replace(text)
            if count > 0:
                records.append(
                    ReplacementRecord(path=relative_path, rule_name=rule.name, count=count)
                )
                file_texts[relative_path] = updated_text

    if ISSUE_CHOOSER_CONFIG in file_texts:
        before = file_texts[ISSUE_CHOOSER_CONFIG]
        after = normalize_empty_config_contacts(before)
        if after != before:
            file_texts[ISSUE_CHOOSER_CONFIG] = after
            records.append(
                ReplacementRecord(path=ISSUE_CHOOSER_CONFIG, rule_name="empty chooser", count=1)
            )

    if not dry_run:
        modified_paths = {record.path for record in records}
        for relative_path, text in file_texts.items():
            if relative_path not in modified_paths:
                continue
            path, display_path = files_by_path[relative_path]
            write_text(path, display_path, text)

    return tuple(records)


@dataclass(frozen=True)
class ScanClassificationContext:
    """Inputs used to classify placeholder scan findings."""

    mappings: tuple[ManifestMapping, ...] = ()
    included_modules: frozenset[str] | None = None
    local_overrides: tuple[LocalOverride, ...] = ()
    template_only_delete_paths: frozenset[str] = frozenset()
    waivers: tuple[PlaceholderWaiver, ...] = ()

    @property
    def is_active(self) -> bool:
        """Return whether classification inputs were supplied."""
        return bool(
            self.mappings
            or self.included_modules is not None
            or self.local_overrides
            or self.template_only_delete_paths
            or self.waivers
        )


def has_wildcard(pattern: str) -> bool:
    """Return whether ``pattern`` contains shell-style wildcard syntax."""
    return any(wildcard in pattern for wildcard in "*?[")


def pattern_specificity(pattern: str) -> tuple[int, int, int]:
    """Return a sortable specificity rank for a manifest path pattern."""
    is_exact = not has_wildcard(pattern)
    literal_length = sum(1 for character in pattern if character not in "*?[]")
    return (int(is_exact), literal_length, pattern.count("/"))


def selected_relation_for_path(
    relative_path: str,
    mappings: tuple[ManifestMapping, ...],
) -> PathRelation | None:
    """Return the most-specific template-sync manifest relation for a path."""
    matches: list[tuple[tuple[int, int, int], ManifestMapping]] = []
    for mapping in mappings:
        if fnmatch.fnmatchcase(relative_path, mapping.pattern):
            matches.append((pattern_specificity(mapping.pattern), mapping))
    if not matches:
        return None

    best_specificity = max(specificity for specificity, _mapping in matches)
    selected = [mapping for specificity, mapping in matches if specificity == best_specificity]
    return PathRelation(
        patterns=tuple(mapping.pattern for mapping in selected),
        requires_all=frozenset(module for mapping in selected for module in mapping.requires_all),
        requires_any=frozenset(module for mapping in selected for module in mapping.requires_any),
    )


def validate_placeholder_manifest_path_scopes(
    manifest: dict[str, Any],
    mappings: tuple[ManifestMapping, ...],
) -> None:
    """Validate every placeholder path scope resolves through the template manifest."""
    path_scopes = {path for token in normalized_manifest_tokens(manifest) for path in token.paths}
    for paths in renderer_path_group_paths(manifest).values():
        path_scopes.update(paths)

    unknown_paths = sorted(
        path_scope
        for path_scope in path_scopes
        if selected_relation_for_path(path_scope, mappings) is None
    )
    if unknown_paths:
        raise PlaceholderError(
            "Placeholder manifest path scope(s) have no template-sync manifest relation: "
            + ", ".join(unknown_paths)
            + "."
        )


# Keep this complete block identical in both standalone YAML readers.
# validate-placeholder-schema-examples.py carries the constants, exception and mixin classes only;
# test_standalone_hook_merge_policy_matches_the_shared_reader checks that partial copy.
# BEGIN TEMPORARY PYYAML 6.0.4/6.0.5 COMPATIBILITY
_YAML_MERGE_TAG = "tag:yaml.org,2002:merge"
_YAML_604 = "6.0.4"
_YAML_605 = "6.0.5"
_YAML_LEGACY_VERSION = "6.0.3"
_YAML_COUNT_OVERFLOW = sys.maxsize + 1
_YAML_ORDERED_CONTEXTS = {
    "tag:yaml.org,2002:omap": "while constructing an ordered map",
    "tag:yaml.org,2002:pairs": "while constructing pairs",
}


class YamlMergeCompatibilityError(Exception):
    """Identify a marked merge diagnostic separately from other YAML errors."""


class _YamlMergeAdmission:
    """Inspect semantic merge dependencies on the original composed document."""

    _yaml: Any
    _yaml_version: str | None
    _merged: bool = False

    if TYPE_CHECKING:
        # The other base of the assembled loader supplies these methods.
        def get_single_node(self) -> Any: ...
        def construct_document(self, node: Any) -> Any: ...
        def flatten_mapping(self, node: Any) -> None: ...

    def _merge_error(self, owner: Any, mark: Any, message: str) -> Exception:
        error_type: type[Exception] = type(
            "MarkedMergeError",
            (self._yaml.constructor.ConstructorError, YamlMergeCompatibilityError),
            {},
        )
        return error_type("while constructing a mapping", owner.start_mark, message, mark)

    def _prepare_merges(self, root: Any) -> None:
        nodes = self._yaml.nodes
        seen: set[Any] = set()
        pending = [root]
        self._merge_plans: dict[Any, tuple[list[tuple[Any, Any]], list[tuple[Any, Any]]]] = {}
        self._ordered_contexts: dict[Any, str] = {}
        self._item_counts: dict[Any, tuple[int, int]] = {}
        while pending:
            node = pending.pop()
            if node in seen:
                continue
            seen.add(node)
            if isinstance(node, nodes.SequenceNode):
                context = _YAML_ORDERED_CONTEXTS.get(node.tag)
                if context is not None:
                    self._ordered_contexts[node.start_mark] = context
                pending.extend(reversed(node.value))
            elif isinstance(node, nodes.MappingNode):
                directives: list[tuple[Any, Any]] = []
                own: list[tuple[Any, Any]] = []
                # The stack visits sibling nodes in source order.
                for key, value in reversed(node.value):
                    pending.extend((value, key))
                for key, value in node.value:
                    if key.tag != _YAML_MERGE_TAG:
                        own.append((key, value))
                        continue
                    if not self._merged:
                        runtime = self._yaml_version or "unknown"
                        raise self._merge_error(
                            node,
                            key.start_mark,
                            f"YAML merge input uses unsupported PyYAML {runtime}; "
                            f"install the verified {_YAML_605} runtime or use explicit mappings",
                        )
                    # Strict loaders own checked_mapping_nodes and reject repeated
                    # semantic merge keys before stock flattening. The permissive
                    # loader needs this check on the original merge sources.
                    if getattr(self, "_yaml_version", None) == _YAML_605 and not hasattr(
                        self, "checked_mapping_nodes"
                    ):
                        candidates = (
                            value.value if isinstance(value, nodes.SequenceNode) else [value]
                        )
                        for source in candidates:
                            if not isinstance(source, nodes.MappingNode):
                                sequence = isinstance(value, nodes.SequenceNode)
                                expected = (
                                    "a mapping" if sequence else "a mapping or list of mappings"
                                )
                                raise self._yaml.constructor.ConstructorError(
                                    "while constructing a mapping",
                                    node.start_mark,
                                    f"expected {expected} for merging, but found {source.id}",
                                    source.start_mark,
                                )
                    directives.append((value, key.start_mark))
                if directives:
                    self._merge_plans[node] = (own, directives)

        self._reject_recursive_merges()

    def _merge_sources(self, directives: list[tuple[Any, Any]]) -> Iterator[tuple[Any, Any]]:
        # Retain one plan entry per directive. A source sequence may be shared.
        nodes = self._yaml.nodes
        for value, mark in directives:
            if isinstance(value, nodes.MappingNode):
                yield value, mark
            elif isinstance(value, nodes.SequenceNode):
                # Stock flattening reports malformed sources. Use legacy insertion order here.
                for source in reversed(value.value):
                    if isinstance(source, nodes.MappingNode):
                        yield source, mark

    def _reject_recursive_merges(self) -> None:
        active: set[Any] = set()
        checked: set[Any] = set()
        for start, (_, directives) in self._merge_plans.items():
            if start in checked:
                continue
            active.add(start)
            stack = [(start, self._merge_sources(directives))]
            while stack:
                owner, remaining = stack[-1]
                edge = next(remaining, None)
                if edge is None:
                    active.remove(owner)
                    checked.add(owner)
                    stack.pop()
                    continue
                source, mark = edge
                if source in active:
                    raise self._merge_error(
                        owner,
                        mark,
                        "recursive YAML merges require a verified corrected PyYAML release",
                    )
                if source not in checked and source in self._merge_plans:
                    active.add(source)
                    stack.append((source, self._merge_sources(self._merge_plans[source][1])))

    def get_single_data(self) -> Any:
        # Replace the stock introduction to construction, preserving its call depth.
        node = self.get_single_node()
        if node is None:
            return None
        self._prepare_merges(node)
        try:
            return self.construct_document(node)
        except self._yaml.constructor.ConstructorError as error:
            counts = self._item_counts.get(error.problem_mark)
            context = self._ordered_contexts.get(error.context_mark)
            if counts is not None and context is not None and error.context == context:
                logical, retained = counts
                problem = f"expected a single mapping item, but found {retained} items"
                if logical != retained and error.problem == problem:
                    if logical == _YAML_COUNT_OVERFLOW:
                        error.problem = "expected a single mapping item, but found more than the supported item count"
                    else:
                        error.problem = f"expected a single mapping item, but found {logical} items"
                    if len(error.args) >= 3 and error.args[2] == problem:
                        error.args = (*error.args[:2], error.problem, *error.args[3:])
            raise


class _YamlMergeCompatibilityLoader(_YamlMergeAdmission):
    """Keep the stock flatten traversal and project before dict construction."""

    _merged = True

    def construct_mapping(self, node: Any, deep: bool = False) -> Any:
        if isinstance(node, self._yaml.nodes.MappingNode):
            # Keep stock dispatch, checks and recursion depth. In particular, do
            # not wrap flatten_mapping on every merge reference.
            self.flatten_mapping(node)
            if node in self._merge_plans:
                self._install_merge_projection(node)
        return self._yaml.constructor.BaseConstructor.construct_mapping(self, node, deep=deep)

    def _install_merge_projection(self, root: Any) -> None:
        # The released constructor already walked this subtree successfully.
        # Restore the bounded legacy ordering bottom-up without recursion.
        stack = [(root, self._merge_sources(self._merge_plans[root][1]))]
        while stack:
            node, remaining = stack[-1]
            edge = next(remaining, None)
            if edge is not None:
                source, _ = edge
                if source in self._merge_plans:
                    stack.append((source, self._merge_sources(self._merge_plans[source][1])))
                continue

            own, directives = self._merge_plans.pop(node)
            first: dict[tuple[Any, Any], tuple[int, tuple[Any, Any]]] = {}
            last: dict[tuple[Any, Any], tuple[int, tuple[Any, Any]]] = {}
            position = 0
            logical = len(own)
            for source, _ in self._merge_sources(directives):
                count, _ = self._item_counts.get(
                    source.start_mark, (len(source.value), len(source.value))
                )
                logical = min(logical + count, _YAML_COUNT_OVERFLOW)
                for pair in source.value:
                    # PyYAML caches construction by node. Preserve the first
                    # evaluation of each distinct pair and its last assignment.
                    occurrence = (position, pair)
                    first.setdefault(pair, occurrence)
                    last.pop(pair, None)
                    last[pair] = occurrence
                    position += 1

            prefix = []
            previous = -1
            for index, pair in merge(first.values(), last.values(), key=itemgetter(0)):
                if index != previous:
                    prefix.append(pair)
                    previous = index
            node.value = prefix + own
            self._item_counts[node.start_mark] = (logical, len(node.value))
            stack.pop()


def _load_yaml_with_merge_compatibility(
    text: str,
    yaml_module: Any,
    loader_type: Any,
    *,
    dependency_error: type[Exception],
    merge_compatibility: bool = True,
) -> Any:
    """Bound integer construction and optionally apply the retained merge policy."""
    # The integer bound remains required after the temporary merge layer retires.
    # Synchronize integer changes in instruction_contract_support.py,
    # replace-template-placeholders.py, and validate-placeholder-schema-examples.py.
    # Run test_bounded_integer_constructor_copies_have_exact_ast_parity in
    # tests/test_instruction_yaml_duplicates.py after changes.
    feature = "SafeLoader class"
    try:
        if not isinstance(loader_type, type):
            raise TypeError("SafeLoader must be a class")
        loader_type = cast(Any, loader_type)
        feature = "implicit resolver table get"
        if not callable(loader_type.yaml_implicit_resolvers.get):
            raise TypeError("implicit resolver table get must be callable")
        feature = "integer constructor table entry"
        _ORIGINAL_INTEGER_CONSTRUCTOR = loader_type.yaml_constructors["tag:yaml.org,2002:int"]
        feature = "callable integer constructor"
        if not callable(_ORIGINAL_INTEGER_CONSTRUCTOR):
            raise TypeError("integer constructor must be callable")
        feature = "ConstructorError exception family"
        error_type = yaml_module.constructor.ConstructorError
        if not isinstance(error_type, type) or not issubclass(error_type, yaml_module.YAMLError):
            raise TypeError("ConstructorError must derive from YAMLError")
        feature = "loader-local integer constructor registration"

        class BoundedIntegerSafeLoader(loader_type):
            """Limit base-60 integers while retaining the installed integer constructor."""

            def construct_bounded_yaml_int(self, node: Any) -> Any:
                """Refuse more than 1000 base-60 places before numeric construction."""
                value = self.construct_scalar(node).replace("_", "")
                if value and value[0] in "+-":
                    value = value[1:]
                # Preserve the installed constructor's zero/binary/hex/octal priority.
                if (
                    value
                    and value[0] != "0"
                    and ":" in value
                    and len(value.split(":", maxsplit=1000)) > 1000
                ):
                    raise yaml_module.constructor.ConstructorError(
                        "while constructing a sexagesimal int",
                        node.start_mark,
                        "exceeded maximum (1000) places",
                    )
                return _ORIGINAL_INTEGER_CONSTRUCTOR(self, node)

        BoundedIntegerSafeLoader.add_constructor(
            "tag:yaml.org,2002:int", BoundedIntegerSafeLoader.construct_bounded_yaml_int
        )
    except (AttributeError, LookupError, TypeError) as error:
        raise dependency_error(
            f"PyYAML feature {feature} is unavailable. This reader requires the retained "
            f"PyYAML 6.0.3/6.0.4/6.0.5 feature set. In a managed environment, restore "
            f"the caller's retained PyYAML requirement. Otherwise use the running interpreter "
            f"{sys.executable!r} with argument list "
            f"['-m', 'pip', 'install', 'PyYAML==6.0.5']."
        ) from error
    loader_type = BoundedIntegerSafeLoader
    if merge_compatibility:
        try:
            value = getattr(yaml_module, "__version__", None)
        except Exception:  # noqa: BLE001
            # Metadata may be absent or unreadable. Never wrap parse errors here.
            value = None
        version = value if type(value) is str else None
        if version != _YAML_LEGACY_VERSION:
            mixin = (
                _YamlMergeCompatibilityLoader
                if version in (_YAML_604, _YAML_605)
                else _YamlMergeAdmission
            )
            loader_type = type(
                "TemporaryYamlMergeLoader",
                (mixin, loader_type),
                {"_yaml": yaml_module, "_yaml_version": version},
            )
    loader = loader_type(text)
    try:
        return loader.get_single_data()
    finally:
        loader.dispose()


# END TEMPORARY PYYAML 6.0.4/6.0.5 COMPATIBILITY


def parse_unique_yaml(text: str, yaml_module: Any) -> Any:
    """Reject duplicate explicit keys through the caller's lazily loaded parser.

    This baseline helper cannot import the optional instruction runtime. Keep
    its safe YAML semantics aligned with that runtime's duplicate-key guard,
    including explicit overrides of inherited values and reused merge aliases.
    """

    feature = "SafeLoader subclass construction"
    try:

        class UniqueKeySafeLoader(yaml_module.SafeLoader):
            """Check original mapping keys without modifying global constructors."""

            def __init__(self, stream: str) -> None:
                """Keep mapping identities local to this parse for safe alias reuse."""
                super().__init__(stream)
                self.checked_mapping_nodes: set[int] = set()

            def flatten_mapping(self, node: Any) -> None:
                """Check keys once before safe merge expansion creates overrides."""
                if id(node) in self.checked_mapping_nodes:
                    return
                self.checked_mapping_nodes.add(id(node))
                explicit_keys: dict[Any, Any] = {}
                merge_key = object()
                for key_node, _ in node.value:
                    if key_node.tag == "tag:yaml.org,2002:merge":
                        key = merge_key
                    elif key_node.tag == "tag:yaml.org,2002:value":
                        key = self.construct_scalar(key_node)
                    else:
                        key = self.construct_object(key_node)
                    if not isinstance(key, Hashable):
                        raise yaml_module.constructor.ConstructorError(
                            "while constructing a mapping",
                            node.start_mark,
                            "found unhashable key",
                            key_node.start_mark,
                        )
                    if key in explicit_keys:
                        raise yaml_module.constructor.ConstructorError(
                            "while constructing a mapping",
                            explicit_keys[key],
                            "found duplicate explicit mapping key",
                            key_node.start_mark,
                        )
                    explicit_keys[key] = key_node.start_mark
                super().flatten_mapping(node)

    except (AttributeError, LookupError, TypeError) as error:
        raise PlaceholderError(
            f"PyYAML feature {feature} is unavailable. This reader requires the retained "
            f"PyYAML 6.0.3/6.0.4/6.0.5 feature set. In a managed environment, restore "
            f"the caller's retained PyYAML requirement. Otherwise use the running interpreter "
            f"{sys.executable!r} with argument list "
            f"['-m', 'pip', 'install', 'PyYAML==6.0.5']."
        ) from error
    return _load_yaml_with_merge_compatibility(
        text, yaml_module, UniqueKeySafeLoader, dependency_error=PlaceholderError
    )


def load_yaml_mapping(
    path: Path,
    display_path: str,
    *,
    yaml_module_loader: Callable[[str], Any] = importlib.import_module,
) -> dict[str, Any]:
    """Load a YAML mapping through an optional lazy dependency."""
    try:
        yaml_module = yaml_module_loader("yaml")
    except ImportError as error:
        raise PlaceholderError(
            "YAML marker or manifest classification is unavailable because PyYAML "
            "is not importable. Supply explicit retained modules only for an "
            "unclassified scan, install PyYAML, or run through the repository's "
            "pre-commit/test environment."
        ) from error
    try:
        parsed = parse_unique_yaml(path.read_text(encoding="utf-8-sig"), yaml_module)
    except OSError as error:
        error_summary = f"{type(error).__name__}: {error.strerror or 'I/O error'}"
        raise PlaceholderError(f"{display_path}: unable to read file ({error_summary}).") from error
    except PlaceholderError:
        raise
    except yaml_module.YAMLError as error:
        raise PlaceholderError(f"{display_path}: invalid YAML ({error}).") from error
    if not isinstance(parsed, dict):
        raise PlaceholderError(f"{display_path}: YAML document must be a mapping.")
    return cast(StructuredObject, parsed)


def parse_template_sync_manifest(
    manifest: dict[str, Any],
) -> tuple[frozenset[str], tuple[ManifestMapping, ...]]:
    """Parse module names and path mappings from .template-sync/manifest.yml."""
    root = manifest.get("template_manifest")
    if not isinstance(root, dict):
        raise PlaceholderError("Template-sync manifest must contain template_manifest mapping.")
    root_mapping = cast(StructuredObject, root)
    raw_modules = root_mapping.get("modules")
    if not isinstance(raw_modules, list):
        raise PlaceholderError("Template-sync manifest must define modules.")
    modules: set[str] = set()
    for raw_module in cast(list[Any], raw_modules):
        if not isinstance(raw_module, dict):
            raise PlaceholderError("Each template-sync manifest module must define a name.")
        module = cast(StructuredObject, raw_module)
        module_name = module.get("name")
        if not isinstance(module_name, str):
            raise PlaceholderError("Each template-sync manifest module must define a name.")
        modules.add(module_name)

    raw_mappings = root_mapping.get("path_mappings")
    if not isinstance(raw_mappings, list):
        raise PlaceholderError("Template-sync manifest must define path_mappings.")
    mappings: list[ManifestMapping] = []
    for raw_mapping in cast(list[Any], raw_mappings):
        if not isinstance(raw_mapping, dict):
            raise PlaceholderError("Each path mapping must define a pattern.")
        mapping = cast(StructuredObject, raw_mapping)
        pattern = mapping.get("pattern")
        if not isinstance(pattern, str):
            raise PlaceholderError("Each path mapping must define a pattern.")
        requires_all = string_list_value(
            mapping.get("requires_all", []),
            "path_mappings[].requires_all must be a list of strings.",
        )
        requires_any = string_list_value(
            mapping.get("requires_any", []),
            "path_mappings[].requires_any must be a list of strings.",
        )
        mappings.append(
            ManifestMapping(
                pattern=pattern,
                requires_all=frozenset(requires_all),
                requires_any=frozenset(requires_any),
            )
        )
    return frozenset(modules), tuple(mappings)


def load_template_sync_manifest_context(
    repo_root: Path,
    manifest_path: str,
    *,
    yaml_module_loader: Callable[[str], Any] = importlib.import_module,
) -> tuple[frozenset[str], tuple[ManifestMapping, ...]]:
    """Load template-sync manifest modules and path mappings."""
    check_fixed_input_spelling(repo_root, manifest_path, allow_external=True, expand_user=True)
    raw_manifest_path = Path(manifest_path).expanduser()
    resolved_manifest_path = (
        raw_manifest_path if raw_manifest_path.is_absolute() else repo_root / raw_manifest_path
    )
    display_path = manifest_path if not raw_manifest_path.is_absolute() else "--manifest"
    manifest = load_yaml_mapping(
        resolved_manifest_path,
        display_path,
        yaml_module_loader=yaml_module_loader,
    )
    modules, mappings = parse_template_sync_manifest(manifest)
    validate_placeholder_manifest_path_scopes(PLACEHOLDER_MANIFEST, mappings)
    return modules, mappings


def normalize_marker_path(raw_path: str, field_name: str) -> tuple[str, bool]:
    """Normalize marker path notation and return ``(path, is_directory)``."""
    if raw_path.endswith("/"):
        normalized = raw_path.rstrip("/")
        is_directory = True
    else:
        normalized = raw_path
        is_directory = False
    safe_repository_path_pattern(normalized, field_name)
    if has_wildcard(normalized):
        raise PlaceholderError(f"{field_name} must not contain glob wildcards.")
    return normalized, is_directory


def parse_local_overrides(raw_records: Any, field_name: str) -> tuple[LocalOverride, ...]:
    """Parse marker-shaped local override records."""
    if raw_records is None:
        return ()
    if not isinstance(raw_records, list):
        raise PlaceholderError(f"{field_name} must be a list.")
    overrides: list[LocalOverride] = []
    for raw_record in cast(list[Any], raw_records):
        if not isinstance(raw_record, dict):
            raise PlaceholderError(f"{field_name}[] must define a string path.")
        record = cast(StructuredObject, raw_record)
        raw_path = record.get("path")
        if not isinstance(raw_path, str):
            raise PlaceholderError(f"{field_name}[] must define a string path.")
        normalized_path, is_directory = normalize_marker_path(
            raw_path,
            f"{field_name}[].path",
        )
        overrides.append(LocalOverride(path=normalized_path, is_directory=is_directory))
    return tuple(overrides)


def parse_placeholder_waivers(raw_records: Any, field_name: str) -> tuple[PlaceholderWaiver, ...]:
    """Parse normalized placeholder waiver records."""
    if raw_records is None:
        return ()
    if not isinstance(raw_records, list):
        raise PlaceholderError(f"{field_name} must be a list.")
    waivers: list[PlaceholderWaiver] = []
    for raw_record in cast(list[Any], raw_records):
        if not isinstance(raw_record, dict):
            raise PlaceholderError(f"{field_name}[] must be an object.")
        record = cast(StructuredObject, raw_record)
        raw_path_pattern = record.get("path_pattern", record.get("path"))
        raw_token_or_kind = record.get("token", record.get("finding_kind"))
        reason = record.get("reason")
        authorization_basis = record.get("authorization_basis")
        reviewed_scope = record.get("reviewed_scope")
        if not all(
            isinstance(value, str)
            for value in (
                raw_path_pattern,
                raw_token_or_kind,
                reason,
                authorization_basis,
                reviewed_scope,
            )
        ):
            raise PlaceholderError(
                f"{field_name}[] must define path or path_pattern, token or finding_kind, "
                "reason, authorization_basis, and reviewed_scope as strings."
            )
        raw_path_pattern = cast(str, raw_path_pattern)
        raw_token_or_kind = cast(str, raw_token_or_kind)
        reason = cast(str, reason)
        authorization_basis = cast(str, authorization_basis)
        reviewed_scope = cast(str, reviewed_scope)
        safe_repository_path_pattern(raw_path_pattern, f"{field_name}[].path")
        waivers.append(
            PlaceholderWaiver(
                path_pattern=raw_path_pattern,
                token_or_kind=raw_token_or_kind,
                reason=reason,
                authorization_basis=authorization_basis,
                reviewed_scope=reviewed_scope,
            )
        )
    return tuple(waivers)


def marker_template_sync_mapping(marker: dict[str, Any]) -> dict[str, Any]:
    """Return marker.template_sync after structural validation."""
    template_sync = marker.get("template_sync")
    if not isinstance(template_sync, dict):
        raise PlaceholderError("Marker must contain template_sync mapping.")
    return cast(StructuredObject, template_sync)


def load_marker_scan_state(
    repo_root: Path,
    marker_path: str,
    *,
    yaml_module_loader: Callable[[str], Any] = importlib.import_module,
) -> tuple[frozenset[str], tuple[LocalOverride, ...], tuple[PlaceholderWaiver, ...]]:
    """Load included modules and placeholder scan records from a marker."""
    check_fixed_input_spelling(repo_root, marker_path, allow_external=True)
    marker = load_yaml_mapping(
        repo_root / marker_path,
        marker_path,
        yaml_module_loader=yaml_module_loader,
    )
    template_sync = marker_template_sync_mapping(marker)
    raw_modules = template_sync.get("included_modules")
    modules = string_list_value(
        raw_modules,
        "template_sync.included_modules must be a list of strings.",
    )
    return (
        frozenset(modules),
        parse_local_overrides(
            template_sync.get("local_overrides"), "template_sync.local_overrides"
        ),
        parse_placeholder_waivers(
            template_sync.get("placeholder_waivers"),
            "template_sync.placeholder_waivers",
        ),
    )


def load_json_scan_records(path: str, repo_root: Path, field_name: str) -> Any:
    """Load an explicit JSON scan input."""
    raw_path = Path(path).expanduser()
    resolved_path = raw_path if raw_path.is_absolute() else repo_root / raw_path
    try:
        return json.loads(resolved_path.read_text(encoding="utf-8"))
    except OSError as error:
        error_summary = f"{type(error).__name__}: {error.strerror or 'I/O error'}"
        raise PlaceholderError(f"{field_name}: unable to read file ({error_summary}).") from error
    except json.JSONDecodeError as error:
        raise PlaceholderError(f"{field_name}: invalid JSON ({error}).") from error


def scan_records_from_json_document(document: Any, field_name: str) -> Any:
    """Return records from a list, direct object, or marker-shaped JSON object."""
    if isinstance(document, list):
        return cast(list[Any], document)
    if isinstance(document, dict):
        root = cast(StructuredObject, document)
        if field_name in root:
            return root[field_name]
        template_sync = root.get("template_sync")
        if isinstance(template_sync, dict) and field_name in template_sync:
            return cast(StructuredObject, template_sync)[field_name]
    raise PlaceholderError(f"JSON input must be a list or contain {field_name}.")


def validate_active_modules(
    active_modules: frozenset[str],
    manifest_modules: frozenset[str],
) -> None:
    """Validate explicit active module names against the template-sync manifest."""
    unknown_modules = active_modules - manifest_modules
    if unknown_modules:
        raise PlaceholderError(
            "Unknown retained module(s): " + ", ".join(sorted(unknown_modules)) + "."
        )


def split_csv_values(value: str | None) -> tuple[str, ...]:
    """Split a comma-separated CLI value into normalized non-empty items."""
    if value is None:
        return ()
    return tuple(item.strip() for item in value.split(",") if item.strip())


def classification_requested(args: argparse.Namespace) -> bool:
    """Return whether scan classification inputs or modes are active."""
    return (
        getattr(args, "scan_mode", SCAN_MODE_DEFAULT) != SCAN_MODE_DEFAULT
        or bool(getattr(args, "retained_modules", None))
        or bool(getattr(args, "retained_modules_csv", None))
        or bool(getattr(args, "marker", None))
        or bool(getattr(args, "local_overrides_file", None))
        or bool(getattr(args, "placeholder_waivers_file", None))
        or bool(getattr(args, "template_only_delete_paths", None))
    )


def selected_classification_inputs(
    args: argparse.Namespace,
) -> tuple[str, frozenset[str] | None, str | None]:
    """Select fixed classification inputs without reading their contents or presence."""
    manifest_path = getattr(args, "manifest", None) or DEFAULT_TEMPLATE_SYNC_MANIFEST_PATH
    explicit_modules = set(getattr(args, "retained_modules", None) or [])
    explicit_modules.update(split_csv_values(getattr(args, "retained_modules_csv", None)))
    included_modules = frozenset(explicit_modules) if explicit_modules else None
    return manifest_path, included_modules, getattr(args, "marker", None)


def build_scan_classification_context(
    args: argparse.Namespace,
    repo_root: Path,
) -> ScanClassificationContext:
    """Build classified scan inputs from CLI arguments."""
    if not classification_requested(args):
        return ScanClassificationContext()

    manifest_path, included_modules, marker_path = selected_classification_inputs(args)
    manifest_modules, mappings = load_template_sync_manifest_context(repo_root, manifest_path)

    local_overrides: tuple[LocalOverride, ...] = ()
    waivers: tuple[PlaceholderWaiver, ...] = ()

    marker_candidate = repo_root / DEFAULT_TEMPLATE_SYNC_MARKER_PATH
    if marker_path is None and included_modules is None:
        check_fixed_input_spelling(repo_root, DEFAULT_TEMPLATE_SYNC_MARKER_PATH)
        if marker_candidate.is_file():
            marker_path = DEFAULT_TEMPLATE_SYNC_MARKER_PATH
    if marker_path is not None:
        marker_modules, marker_overrides, marker_waivers = load_marker_scan_state(
            repo_root,
            marker_path,
        )
        if included_modules is None:
            included_modules = marker_modules
        local_overrides = (*local_overrides, *marker_overrides)
        waivers = (*waivers, *marker_waivers)

    if included_modules is None:
        raise PlaceholderError(
            "Classified placeholder scans require explicit --retained-module values "
            "or a readable .template-sync/marker.yml with included_modules."
        )
    validate_active_modules(included_modules, manifest_modules)

    local_overrides_file = getattr(args, "local_overrides_file", None)
    if local_overrides_file is not None:
        document = load_json_scan_records(local_overrides_file, repo_root, "--local-overrides-file")
        local_overrides = (
            *local_overrides,
            *parse_local_overrides(
                scan_records_from_json_document(document, "local_overrides"),
                "local_overrides",
            ),
        )

    placeholder_waivers_file = getattr(args, "placeholder_waivers_file", None)
    if placeholder_waivers_file is not None:
        document = load_json_scan_records(
            placeholder_waivers_file,
            repo_root,
            "--placeholder-waivers-file",
        )
        waivers = (
            *waivers,
            *parse_placeholder_waivers(
                scan_records_from_json_document(document, "placeholder_waivers"),
                "placeholder_waivers",
            ),
        )

    raw_template_only_delete_paths = getattr(args, "template_only_delete_paths", None) or ()
    template_only_delete_paths = frozenset(
        safe_repository_path_pattern(path, "--template-only-delete-path")
        for path in cast(Sequence[str], raw_template_only_delete_paths)
    )
    return ScanClassificationContext(
        mappings=mappings,
        included_modules=included_modules,
        local_overrides=local_overrides,
        template_only_delete_paths=template_only_delete_paths,
        waivers=waivers,
    )


def matching_waiver(
    finding: ScanFinding,
    classification_context: ScanClassificationContext,
) -> PlaceholderWaiver | None:
    """Return the first structured waiver that covers a finding."""
    for waiver in classification_context.waivers:
        if waiver.matches(
            relative_path=finding.path,
            token_name=finding.token_name,
            finding_kind=finding.kind,
        ):
            return waiver
    return None


def local_override_matches(
    relative_path: str,
    local_overrides: tuple[LocalOverride, ...],
) -> bool:
    """Return whether any local override covers ``relative_path``."""
    return any(local_override.matches(relative_path) for local_override in local_overrides)


def classify_finding(
    finding: ScanFinding,
    classification_context: ScanClassificationContext | None,
) -> ScanFinding:
    """Return ``finding`` with manifest relation, context, disposition, and waiver state."""
    if classification_context is None or not classification_context.is_active:
        return finding

    relation = selected_relation_for_path(finding.path, classification_context.mappings)
    manifest_relation = relation.description if relation is not None else None
    is_template_only_delete = finding.path in classification_context.template_only_delete_paths
    is_local_override = local_override_matches(
        finding.path,
        classification_context.local_overrides,
    )

    if is_template_only_delete:
        context = CONTEXT_TEMPLATE_ONLY_DELETE
        disposition = DISPOSITION_PRUNED_INFORMATIONAL
    elif is_local_override:
        context = CONTEXT_LOCAL_OVERRIDE
        if relation is None:
            disposition = DISPOSITION_UNKNOWN_OWNER_REVIEW
        elif relation.is_retained_by(classification_context.included_modules or ()):
            disposition = DISPOSITION_RETAINED_HARD_FAILURE
        else:
            disposition = DISPOSITION_PRUNED_INFORMATIONAL
    elif relation is None:
        context = CONTEXT_UNKNOWN_PATH
        disposition = DISPOSITION_UNKNOWN_OWNER_REVIEW
    elif relation.is_retained_by(classification_context.included_modules or ()):
        context = CONTEXT_RETAINED_PATH
        disposition = DISPOSITION_RETAINED_HARD_FAILURE
    else:
        context = CONTEXT_EXCLUDED_MODULE_PATH
        disposition = DISPOSITION_PRUNED_INFORMATIONAL

    waiver = matching_waiver(finding, classification_context)
    waiver_state = WAIVER_STATE_NONE
    if waiver is not None:
        disposition = DISPOSITION_WAIVED_INFORMATIONAL
        waiver_state = WAIVER_STATE_APPLIED

    return ScanFinding(
        kind=finding.kind,
        path=finding.path,
        line_number=finding.line_number,
        matched_text=finding.matched_text,
        message=finding.message,
        token_name=finding.token_name,
        manifest_relation=manifest_relation,
        failure_disposition=disposition,
        context=context,
        waiver_state=waiver_state,
    )


def finding_fails_scan(finding: ScanFinding, scan_mode: str) -> bool:
    """Return whether one classified finding should fail a scan mode."""
    if scan_mode == SCAN_MODE_REPORT:
        return False
    if finding.failure_disposition == DISPOSITION_WAIVED_INFORMATIONAL:
        return False
    if scan_mode == SCAN_MODE_RETAINED_HARD:
        return finding.failure_disposition in {
            DISPOSITION_RETAINED_HARD_FAILURE,
            DISPOSITION_UNKNOWN_OWNER_REVIEW,
        }
    return True


def scan_has_failures(findings: Iterable[ScanFinding], scan_mode: str) -> bool:
    """Return whether a scan result should be non-zero."""
    return any(finding_fails_scan(finding, scan_mode) for finding in findings)


def build_unresolved_scan_patterns() -> (
    tuple[tuple[str, str, str, re.Pattern[str], tuple[str, ...]], ...]
):
    """Return unresolved placeholder scan patterns from the replacement allowlist."""
    patterns: list[tuple[str, str, str, re.Pattern[str], tuple[str, ...]]] = []
    for token in PLACEHOLDER_TOKEN_SPECS:
        name = token.name
        placeholder = token.placeholder
        pattern = (
            OWNER_REPO_NON_PATH_SEGMENT_PATTERN
            if token.replacement_style == TOKEN_STYLE_OWNER_REPO
            else (
                re.compile(rf"{re.escape(placeholder)}{URL_BOUNDARY_PATTERN}")
                if token.replacement_style == TOKEN_STYLE_GITHUB_URL
                else re.compile(re.escape(placeholder))
            )
        )
        patterns.append((name, token.finding_kind, placeholder, pattern, token.paths))
    return tuple(patterns)


def iter_regex_matches(text: str, pattern: re.Pattern[str]) -> Iterable[tuple[int, str]]:
    """Yield ``(line_number, matched_text)`` for every regex match."""
    for line_number, line in enumerate(text.splitlines(), start=1):
        for match in pattern.finditer(line):
            yield line_number, match.group(0)


def scan_unresolved_placeholders(
    repo_root: Path,
    classification_context: ScanClassificationContext | None = None,
) -> tuple[ScanFinding, ...]:
    """Scan allowlisted files for unresolved approved placeholders."""
    findings: list[ScanFinding] = []
    for name, finding_kind, _placeholder, pattern, paths in build_unresolved_scan_patterns():
        for relative_path in paths:
            if not has_wildcard(relative_path):
                check_fixed_input_spelling(repo_root, relative_path)
            path = resolve_repo_path(repo_root, relative_path)
            if not path.exists():
                continue
            if not path.is_file():
                raise PlaceholderError(f"{relative_path}: expected a regular file.")
            text = read_text(path, relative_path)
            for line_number, matched_text in iter_regex_matches(text, pattern):
                findings.append(
                    classify_finding(
                        ScanFinding(
                            kind=finding_kind,
                            path=relative_path,
                            line_number=line_number,
                            matched_text=matched_text,
                            message=f"replace approved placeholder '{name}'",
                            token_name=name,
                        ),
                        classification_context,
                    )
                )
    return tuple(findings)


def repository_relative_path(path: Path, repo_root: Path) -> str:
    """Return a POSIX-style path relative to the repository root."""
    return path.relative_to(repo_root).as_posix()


def iter_safe_repository_files(repo_root: Path) -> Iterable[tuple[str, Path]]:
    """Yield regular repository files without following symlinks."""
    root = repo_root.resolve()
    for current_root, dir_names, file_names in os.walk(root, topdown=True, followlinks=False):
        current_path = Path(current_root)
        retained_dir_names: list[str] = []
        for dir_name in dir_names:
            candidate = current_path / dir_name
            if dir_name in SKIPPED_DISCOVERY_DIRS or candidate.is_symlink():
                continue
            retained_dir_names.append(dir_name)
        dir_names[:] = retained_dir_names

        for file_name in file_names:
            file_path = current_path / file_name
            if file_path.is_symlink() or not file_path.is_file():
                continue
            resolved_file_path = file_path.resolve()
            try:
                resolved_file_path.relative_to(root)
            except ValueError:
                continue
            yield repository_relative_path(resolved_file_path, root), resolved_file_path


def build_corruption_patterns(repository: str) -> tuple[tuple[re.Pattern[str], str], ...]:
    """Return common broad-replacement corruption patterns for ``repository``."""
    _owner, repo = parse_repository(repository)
    escaped_repository = re.escape(repository)
    escaped_repo = re.escape(repo)
    return (
        (
            re.compile(f"{escaped_repository}RT"),
            "REPORT appears to have been changed by OWNER/REPO replacement",
        ),
        (
            re.compile(f"{escaped_repository}SITORY"),
            "REPOSITORY appears to have been changed by OWNER/REPO replacement",
        ),
        (
            re.compile(f"{escaped_repository}SITORIES"),
            "REPOSITORIES appears to have been changed by OWNER/REPO replacement",
        ),
        (
            re.compile(rf"(?<!/){escaped_repo}RT"),
            "REPORT appears to have been changed by broad REPO replacement",
        ),
        (
            re.compile(rf"(?<!/){escaped_repo}SITORY"),
            "REPOSITORY appears to have been changed by broad REPO replacement",
        ),
        (
            re.compile(rf"(?<!/){escaped_repo}SITORIES"),
            "REPOSITORIES appears to have been changed by broad REPO replacement",
        ),
    )


def scan_corruption_patterns(
    repo_root: Path,
    repository: str | None,
    classification_context: ScanClassificationContext | None = None,
) -> tuple[ScanFinding, ...]:
    """Scan repository text files for common broad-replacement corruption."""
    if repository is None:
        return ()

    findings: list[ScanFinding] = []
    patterns = build_corruption_patterns(repository)
    for relative_path, path in iter_safe_repository_files(repo_root):
        try:
            text = path.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            continue
        except OSError as error:
            error_summary = f"{type(error).__name__}: {error.strerror or 'I/O error'}"
            raise PlaceholderError(
                f"{relative_path}: unable to read file ({error_summary})."
            ) from error

        for pattern, message in patterns:
            for line_number, matched_text in iter_regex_matches(text, pattern):
                findings.append(
                    classify_finding(
                        ScanFinding(
                            kind="possible-corruption",
                            path=relative_path,
                            line_number=line_number,
                            matched_text=matched_text,
                            message=message,
                        ),
                        classification_context,
                    )
                )
    return tuple(findings)


def scan_repository(
    repo_root: Path,
    repository: str | None = None,
    classification_context: ScanClassificationContext | None = None,
) -> tuple[ScanFinding, ...]:
    """Scan for unresolved placeholders and common substitution corruption."""
    if repository is not None:
        parse_repository(repository)
    return scan_unresolved_placeholders(
        repo_root,
        classification_context,
    ) + scan_corruption_patterns(
        repo_root,
        repository,
        classification_context,
    )


def add_args_file_options(parser: argparse.ArgumentParser) -> None:
    """Add explicit argument-file options to one subcommand parser."""
    parser.add_argument(
        "--args-file",
        default=None,
        help="JSON or YAML file containing shell-safe argument values for this command.",
    )
    parser.add_argument(
        "--args-format",
        choices=ARGS_FILE_FORMATS,
        default=None,
        help="Explicit args-file format; overrides the file extension.",
    )


def add_scan_classification_options(parser: argparse.ArgumentParser) -> None:
    """Add classified scan options to a subcommand parser."""
    parser.add_argument(
        "--scan-mode",
        choices=SCAN_MODES,
        default=SCAN_MODE_DEFAULT,
        help=(
            "Scan pass/fail mode. default preserves legacy behavior; report emits "
            "classified findings without failing; retained-hard fails retained or "
            "unknown-owner findings while treating pruned findings as informational."
        ),
    )
    parser.add_argument(
        "--manifest",
        default=None,
        help=(
            "Template-sync manifest path for classified scans. Defaults to "
            f"{DEFAULT_TEMPLATE_SYNC_MANIFEST_PATH} when classification is requested."
        ),
    )
    parser.add_argument(
        "--marker",
        default=None,
        help=(
            "Template-sync marker path used to derive retained modules, local overrides, "
            "and durable placeholder waivers."
        ),
    )
    parser.add_argument(
        "--retained-module",
        dest="retained_modules",
        action="append",
        default=None,
        help="Retained template-sync module for classified scans. May be repeated.",
    )
    parser.add_argument(
        "--retained-modules",
        dest="retained_modules_csv",
        default=None,
        help="Comma-separated retained template-sync modules for classified scans.",
    )
    parser.add_argument(
        "--local-overrides-file",
        default=None,
        help="JSON file containing marker-shaped local_overrides records for planning scans.",
    )
    parser.add_argument(
        "--placeholder-waivers-file",
        default=None,
        help="JSON file containing placeholder_waivers records for planning scans.",
    )
    parser.add_argument(
        "--template-only-delete-path",
        dest="template_only_delete_paths",
        action="append",
        default=None,
        help="Path scheduled for template-only deletion during a planning scan. May be repeated.",
    )


def args_file_format_for_path(path: Path, args_format: str | None) -> str:
    """Return the parser format selected by override or recognized file extension."""
    if args_format is not None:
        return args_format
    # Apply the shared materialization basename rule without importing its dependencies.
    name = path.name.lower()
    for extension, inferred_format in ARGS_FILE_EXTENSION_FORMATS.items():
        if len(name) > len(extension) and name.endswith(extension):
            return inferred_format
    raise PlaceholderError(
        "Unable to determine --args-file format from extension; use "
        "--args-format json or --args-format yaml, or name the file with "
        "a .json, .yaml, or .yml extension."
    )


def read_args_file_text(path: Path) -> str:
    """Read an explicit args file path."""
    try:
        # Tolerate a leading UTF-8 BOM (e.g. PowerShell `Set-Content -Encoding UTF8`).
        return path.read_text(encoding="utf-8-sig")
    except OSError as error:
        error_summary = f"{type(error).__name__}: {error.strerror or 'I/O error'}"
        raise PlaceholderError(f"--args-file: unable to read file ({error_summary}).") from error


def load_json_args_file(path: Path) -> dict[str, Any]:
    """Load a JSON args file that must contain an object."""

    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        """Reject duplicate names before a mapping loses their earlier values."""
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise PlaceholderError(f"--args-file: duplicate JSON object key {key!r}.")
            result[key] = value
        return result

    text = read_args_file_text(path)
    try:
        parsed = json.loads(text, object_pairs_hook=unique_object)
    except json.JSONDecodeError as error:
        raise PlaceholderError(f"--args-file: invalid JSON ({error}).") from error
    if not isinstance(parsed, dict):
        raise PlaceholderError("--args-file must contain a JSON object.")
    return cast(StructuredObject, parsed)


def load_yaml_args_file(
    path: Path,
    *,
    yaml_module_loader: Callable[[str], Any] = importlib.import_module,
) -> dict[str, Any]:
    """Load a YAML args file through the retained YAML parser path."""
    try:
        yaml_module = yaml_module_loader("yaml")
    except ImportError as error:
        raise PlaceholderError(
            "YAML --args-file support is unavailable because the retained YAML "
            "parser is not importable. Convert the args file to JSON or enable "
            "the repository's retained YAML support."
        ) from error
    text = read_args_file_text(path)
    try:
        parsed = parse_unique_yaml(text, yaml_module)
    except PlaceholderError:
        raise
    except yaml_module.YAMLError as error:
        raise PlaceholderError(f"--args-file: invalid YAML ({error}).") from error
    if not isinstance(parsed, dict):
        raise PlaceholderError("--args-file must contain a YAML mapping.")
    return cast(StructuredObject, parsed)


def load_args_file_mapping(
    raw_path: str,
    args_format: str | None,
    *,
    yaml_module_loader: Callable[[str], Any] = importlib.import_module,
) -> dict[str, Any]:
    """Load an explicit JSON or YAML argument file."""
    path = Path(raw_path).expanduser()
    selected_format = args_file_format_for_path(path, args_format)
    if selected_format == "json":
        return load_json_args_file(path)
    if selected_format == "yaml":
        return load_yaml_args_file(path, yaml_module_loader=yaml_module_loader)
    raise AssertionError(f"Unhandled args-file format: {selected_format}")


def cli_supplied_fields(
    argv: Sequence[str],
    flags_by_field: Mapping[str, Sequence[str]],
) -> set[str]:
    """Return argument destinations supplied directly on the command line."""
    supplied: set[str] = set()
    flag_to_field = {
        flag: field_name for field_name, flags in flags_by_field.items() for flag in flags
    }
    for token in argv:
        flag = token.split("=", 1)[0]
        field_name = flag_to_field.get(flag)
        if field_name is not None:
            supplied.add(field_name)
    return supplied


def validate_args_file_value(field_name: str, value: Any) -> Any:
    """Validate one args-file value and return its normalized representation."""
    if value is None:
        return None
    if field_name in STRING_ARGS_FILE_FIELDS:
        if not isinstance(value, str):
            raise PlaceholderError(f"--args-file field {field_name!r} must be a string.")
        return value
    if field_name in LIST_STRING_ARGS_FILE_FIELDS:
        return tuple(
            string_list_value(
                value,
                f"--args-file field {field_name!r} must be a list of strings.",
            )
        )
    if field_name in BOOLEAN_ARGS_FILE_FIELDS:
        if not isinstance(value, bool):
            raise PlaceholderError(f"--args-file field {field_name!r} must be a boolean.")
        return value
    raise AssertionError(f"Unhandled args-file field: {field_name}")


def apply_args_file_values(
    args: argparse.Namespace,
    *,
    argv: Sequence[str],
    allowed_fields: frozenset[str],
    flags_by_field: Mapping[str, Sequence[str]],
) -> argparse.Namespace:
    """Merge args-file values into parsed args, with CLI flags taking precedence."""
    if args.args_file is None:
        return args
    args_file_values = load_args_file_mapping(args.args_file, args.args_format)
    unknown_fields = sorted(set(args_file_values) - allowed_fields)
    if unknown_fields:
        raise PlaceholderError("Unknown --args-file field(s): " + ", ".join(unknown_fields) + ".")
    direct_cli_fields = cli_supplied_fields(argv, flags_by_field)
    for field_name, raw_value in args_file_values.items():
        if field_name in direct_cli_fields:
            continue
        if raw_value is None:
            continue
        setattr(args, field_name, validate_args_file_value(field_name, raw_value))
    return args


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse command-line arguments."""
    argv = tuple(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(description="Replace and audit exact template placeholders.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    replace_parser = subparsers.add_parser("replace", help="replace approved placeholders")
    add_args_file_options(replace_parser)
    replace_parser.add_argument("--repo-root", default=None, help="repository root")
    add_scan_classification_options(replace_parser)
    replace_parser.add_argument(
        "--host-provider",
        choices=HOST_PROVIDERS,
        default=None,
        help=(
            "Host-provider mode: github, github-enterprise-server, "
            "azure-devops-services, or dual."
        ),
    )
    replace_parser.add_argument("--repository", default=None, help="replacement OWNER/REPO value")
    replace_parser.add_argument(
        "--github-host",
        default="github.com",
        help="GitHub or GHES host for approved template URL contexts",
    )
    replace_parser.add_argument(
        "--azure-devops-organization",
        default=None,
        help="Azure DevOps Services organization name.",
    )
    replace_parser.add_argument(
        "--azure-devops-organization-url",
        default=None,
        help=(
            "Azure DevOps Services organization URL, either "
            "https://dev.azure.com/<organization> or "
            "https://<organization>.visualstudio.com."
        ),
    )
    replace_parser.add_argument(
        "--azure-devops-project",
        default=None,
        help="Azure DevOps project name.",
    )
    replace_parser.add_argument(
        "--azure-devops-project-url",
        default=None,
        help="Validated Azure DevOps project URL override.",
    )
    replace_parser.add_argument(
        "--azure-devops-repository",
        default=None,
        help="Azure Repos repository name.",
    )
    replace_parser.add_argument(
        "--azure-devops-repository-url",
        default=None,
        help="Validated Azure Repos repository web URL override.",
    )
    replace_parser.add_argument(
        "--azure-devops-clone-url",
        default=None,
        help="Validated Azure Repos HTTPS clone URL override without embedded credentials.",
    )
    replace_parser.add_argument(
        "--azure-devops-default-branch",
        default=None,
        help="Azure Repos default branch name; defaults to main.",
    )
    replace_parser.add_argument(
        "--azure-boards-policy",
        choices=AZURE_DEVOPS_BOARDS_POLICIES,
        default=None,
        help="Azure Boards intake policy for first-adoption reporting.",
    )
    replace_parser.add_argument(
        "--azure-repos-pr-template-policy",
        choices=AZURE_DEVOPS_PR_TEMPLATE_POLICIES,
        default=None,
        help="Azure Repos pull request template policy.",
    )
    replace_parser.add_argument(
        "--azure-branch-policy-reviewer-guidance",
        choices=AZURE_DEVOPS_BRANCH_POLICY_POLICIES,
        default=None,
        help="Azure Repos branch policy reviewer-guidance status.",
    )
    replace_parser.add_argument(
        "--azure-security-intake-policy",
        choices=AZURE_DEVOPS_SECURITY_INTAKE_POLICIES,
        default=None,
        help="Azure security intake policy for SECURITY.md and first-adoption reporting.",
    )
    replace_parser.add_argument(
        "--azure-security-product-enablement",
        choices=AZURE_DEVOPS_SECURITY_PRODUCT_POLICIES,
        default=None,
        help="Azure DevOps Services security product enablement status.",
    )
    replace_parser.add_argument(
        "--azure-dependency-update-policy",
        choices=AZURE_DEVOPS_DEPENDENCY_UPDATE_POLICIES,
        default=None,
        help="Azure Repos dependency update policy status.",
    )
    replace_parser.add_argument(
        "--codeowners-owner",
        default=None,
        help="replacement CODEOWNERS owner, e.g. @octocat or @org/team",
    )
    replace_parser.add_argument(
        "--conduct-contact",
        default=None,
        help=(
            "replacement Code of Conduct contact method; defaults to "
            "--security-contact when supplied"
        ),
    )
    replace_parser.add_argument(
        "--conduct-contact-sentence",
        default=None,
        help="replacement full Code of Conduct reporting sentence",
    )
    replace_parser.add_argument(
        "--security-contact",
        default=None,
        help=(
            "replacement security contact method; required for contact-only and "
            "both security reporting modes"
        ),
    )
    replace_parser.add_argument(
        "--security-contact-section",
        default=None,
        help="replacement whole SECURITY.md contact section for contact-based modes",
    )
    replace_parser.add_argument(
        "--security-reporting-mode",
        choices=SECURITY_REPORTING_MODES,
        default=None,
        help=(
            "security reporting mode: github-private-only, contact-only, or both; "
            "omitting this while supplying --security-contact preserves the "
            "backward-compatible both mode"
        ),
    )
    replace_parser.add_argument(
        "--issue-label-policy",
        choices=ISSUE_LABEL_POLICIES,
        default=None,
        help="Issue-template label policy: existing, create-manual-follow-up, omit, or custom.",
    )
    replace_parser.add_argument(
        "--issue-label",
        dest="issue_labels",
        action="append",
        default=None,
        help="Custom issue label for --issue-label-policy custom. May be repeated.",
    )
    replace_parser.add_argument(
        "--discussions-policy",
        choices=DISCUSSIONS_POLICIES,
        default=None,
        help=(
            "Issue-template Discussions contact-link policy: enabled, disabled, "
            "deferred-planned-render, or deferred-not-rendered."
        ),
    )
    replace_parser.add_argument(
        "--collaboration-policy-follow-up-status",
        default=None,
        help=(
            "Single source status text from _TODO-repo-init.md for label or "
            "Discussions policies that leave manual setup open."
        ),
    )
    replace_parser.add_argument(
        "--vscode-title",
        default=None,
        help="replacement VS Code window title; defaults to the repository name",
    )
    replace_parser.add_argument("--package-name", default=None, help="replacement package name")
    replace_parser.add_argument(
        "--package-description",
        default=None,
        help="replacement package description",
    )
    replace_parser.add_argument("--package-author", default=None, help="replacement package author")
    replace_parser.add_argument(
        "--package-version",
        default=None,
        help="replacement package version; updates package-lock root version fields",
    )
    replace_parser.add_argument(
        "--package-keyword",
        dest="package_keywords",
        action="append",
        default=None,
        help="replacement package keyword; may be repeated",
    )
    replace_parser.add_argument("--dry-run", action="store_true", help="report without writing")

    scan_parser = subparsers.add_parser("scan", help="scan for unresolved placeholders")
    add_args_file_options(scan_parser)
    scan_parser.add_argument("--repo-root", default=None, help="repository root")
    add_scan_classification_options(scan_parser)
    scan_parser.add_argument(
        "--repository",
        default=None,
        help="optional OWNER/REPO value used to detect common corruption patterns",
    )
    args = parser.parse_args(argv)
    if args.command == "replace":
        return apply_args_file_values(
            args,
            argv=argv,
            allowed_fields=REPLACE_ARGS_FILE_FIELDS,
            flags_by_field=REPLACE_CLI_FLAGS,
        )
    if args.command == "scan":
        return apply_args_file_values(
            args,
            argv=argv,
            allowed_fields=SCAN_ARGS_FILE_FIELDS,
            flags_by_field=SCAN_CLI_FLAGS,
        )
    raise AssertionError(f"Unhandled command: {args.command}")


def print_replacement_records(records: Iterable[ReplacementRecord]) -> None:
    """Print a replacement summary."""
    records = tuple(records)
    if not records:
        print("No approved placeholders were replaced.")
        return
    print("Approved placeholder replacements:")
    for record in records:
        print(f"  - {record.path}: {record.rule_name} ({record.count})")


def print_scan_findings(findings: Iterable[ScanFinding]) -> None:
    """Print scan findings."""
    findings = tuple(findings)
    if not findings:
        print("Placeholder scan passed.")
        return
    print("Placeholder scan found issues:")
    for finding in findings:
        print(f"  - {finding.format_message()}")


def preflight_classification_input_spellings(args: argparse.Namespace, repo_root: Path) -> None:
    """Check applicable fixed names without parsing pre-render classification content."""
    if not classification_requested(args):
        return
    manifest_path, included_modules, marker_path = selected_classification_inputs(args)
    check_fixed_input_spelling(repo_root, manifest_path, allow_external=True, expand_user=True)
    if marker_path is not None:
        check_fixed_input_spelling(repo_root, marker_path, allow_external=True)
    elif included_modules is None:
        check_fixed_input_spelling(repo_root, DEFAULT_TEMPLATE_SYNC_MARKER_PATH)


def run_replace(args: argparse.Namespace) -> int:
    """Run the replacement command."""
    repo_root = resolve_repo_root(args.repo_root)
    context = build_replacement_context(
        host_provider=args.host_provider,
        repository=args.repository,
        github_host=args.github_host,
        azure_devops_organization=args.azure_devops_organization,
        azure_devops_organization_url=args.azure_devops_organization_url,
        azure_devops_project=args.azure_devops_project,
        azure_devops_project_url=args.azure_devops_project_url,
        azure_devops_repository=args.azure_devops_repository,
        azure_devops_repository_url=args.azure_devops_repository_url,
        azure_devops_clone_url=args.azure_devops_clone_url,
        azure_devops_default_branch=args.azure_devops_default_branch,
        azure_boards_policy=args.azure_boards_policy,
        azure_repos_pr_template_policy=args.azure_repos_pr_template_policy,
        azure_branch_policy_reviewer_guidance=args.azure_branch_policy_reviewer_guidance,
        azure_security_intake_policy=args.azure_security_intake_policy,
        azure_security_product_enablement=args.azure_security_product_enablement,
        azure_dependency_update_policy=args.azure_dependency_update_policy,
        codeowners_owner=args.codeowners_owner,
        conduct_contact=args.conduct_contact,
        conduct_contact_sentence=args.conduct_contact_sentence,
        security_contact=args.security_contact,
        security_contact_section=args.security_contact_section,
        security_reporting_mode=args.security_reporting_mode,
        issue_label_policy=args.issue_label_policy,
        issue_labels=args.issue_labels,
        discussions_policy=args.discussions_policy,
        collaboration_policy_follow_up_status=args.collaboration_policy_follow_up_status,
        vscode_title=args.vscode_title,
        package_name=args.package_name,
        package_description=args.package_description,
        package_author=args.package_author,
        package_version=args.package_version,
        package_keywords=args.package_keywords,
    )
    if not args.dry_run:
        preflight_classification_input_spellings(args, repo_root)
        future_inputs = {
            relative_path
            for _name, _kind, _placeholder, _pattern, paths in build_unresolved_scan_patterns()
            for relative_path in paths
            if not has_wildcard(relative_path)
        }
        for relative_path in sorted(future_inputs):
            check_fixed_input_spelling(repo_root, relative_path)
    records = replace_placeholders(repo_root=repo_root, context=context, dry_run=args.dry_run)
    print_replacement_records(records)

    if args.dry_run:
        return 0

    classification_context = build_scan_classification_context(args, repo_root)

    findings = scan_repository(
        repo_root=repo_root,
        repository=context.repository,
        classification_context=classification_context,
    )
    print_scan_findings(findings)
    return 1 if scan_has_failures(findings, args.scan_mode) else 0


def run_scan(args: argparse.Namespace) -> int:
    """Run the scan command."""
    repo_root = resolve_repo_root(args.repo_root)
    classification_context = build_scan_classification_context(args, repo_root)
    findings = scan_repository(
        repo_root=repo_root,
        repository=args.repository,
        classification_context=classification_context,
    )
    print_scan_findings(findings)
    return 1 if scan_has_failures(findings, args.scan_mode) else 0


def main(argv: Sequence[str] | None = None) -> int:
    """Run the placeholder helper CLI."""
    try:
        args = parse_args(argv)
        if args.command == "replace":
            return run_replace(args)
        if args.command == "scan":
            return run_scan(args)
    except PlaceholderError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    raise AssertionError(f"Unhandled command: {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())
