"""Bootstrap durable first-adoption state before template pruning."""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import sys
import tempfile
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from types import TracebackType
from typing import Any, Literal, NoReturn, TextIO, TypedDict, cast

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import first_adoption_state  # noqa: E402
import generate_sync_candidates as sync_candidates  # noqa: E402
import initialize_adoption_journal  # noqa: E402
import run_first_adoption_checks as first_adoption_checks  # noqa: E402
from source_review_state import read_adopter_tasks  # noqa: E402
from template_sync_materialization_helpers import (  # noqa: E402
    DEFAULT_MANIFEST_PATH,
    DEFAULT_MANIFEST_SCHEMA_PATH,
    DEFAULT_MARKER_PATH,
    DEFAULT_MARKER_SCHEMA_PATH,
    TemplateSyncMaterializationError,
    format_marker_yaml,
    has_wildcard,
    is_protected_manifest_pattern,
    is_string_list,
    os_error_summary,
    repository_relative_path,
    resolve_safe_repository_target_path,
    validate_marker_yaml_text,
    write_repository_relative_file_bytes,
)

BOOTSTRAP_STATE_SCHEMA_VERSION = first_adoption_state.BOOTSTRAP_STATE_SCHEMA_VERSION
BOOTSTRAP_STATE_BEGIN = first_adoption_state.BOOTSTRAP_STATE_BEGIN
BOOTSTRAP_STATE_END = first_adoption_state.BOOTSTRAP_STATE_END
ExistingBootstrapState = first_adoption_state.ExistingBootstrapState
DEFAULT_SOURCE_REPO = "https://github.com/franklesniak/copilot-repo-template.git"
DEFAULT_ADOPTION_MODE = "minimal-preservation"
NOT_YET_ASKED = "not_yet_asked"
RESOLVED_STATUS = "resolved"
DEFERRED_STATUS = "asked_and_deferred"
MANUAL_REVIEW_STATUS = "unavailable_manual_review_required"
EXPLICIT_UNRESOLVED_STATUSES = frozenset({DEFERRED_STATUS, MANUAL_REVIEW_STATUS})
UNRESOLVED_STATUSES = EXPLICIT_UNRESOLVED_STATUSES | {NOT_YET_ASKED}
MODULE_SELECTION_KEY = "template_sync.included_modules"
MODULE_ANSWER_PREFIX = "Recorded modules: "
EMPTY_MODULE_ANSWER = MODULE_ANSWER_PREFIX + "[]"
MODULE_NAME_PATTERN = r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*"
MODULE_ANSWER_PATTERN = re.compile(
    rf"{re.escape(MODULE_ANSWER_PREFIX)}(?P<modules>{MODULE_NAME_PATTERN}"
    rf"(?:, {MODULE_NAME_PATTERN})*)"
)
PROTECTED_CATEGORY = "protected_file_authorization"
PROTECTED_SINGLE_ROW = "Ledger decision: "
PROTECTED_MULTIPLE_ROWS = "Ledger rows in source order: "
PROTECTED_ROW_MODE = " (adoption mode: "
PROTECTED_ROW_REASON = "; reason: "
PROTECTED_ROW_SEPARATOR = "; "
PROTECTED_LEDGER_DECISIONS = frozenset(
    {"needs maintainer decision", "local override", "local ownership"}
)
PROTECTED_MARKER_DECISION_PREFIX = "protected decision: "
PROTECTED_MARKER_ACTIONS = frozenset(
    {"TAKE", "MERGE", "SKIP", "REMOVE-LOCAL", "DEFER", "PROTECTED-REVIEW"}
)
PROTECTED_ORDERED_ROW_START = re.compile(
    re.escape(")" + PROTECTED_ROW_SEPARATOR)
    + r"(?P<decision>[^();]+)"
    + re.escape(PROTECTED_ROW_MODE)
)
MARKER_ANSWER = "Recorded in template_sync.protected_file_decisions."
LEDGER_ANSWER = "Recorded in the template adoption ledger."
LEDGER_EVIDENCE = "Template Adoption Ledger"
RESPONSE_FIELDS = ("status", "answer", "evidence", "dependent_file_status")
DECISION_FIELDS = (
    "key",
    "category",
    "question",
    "status",
    "answer",
    "evidence",
    "owner",
    "updated_utc",
    "dependent_files",
    "dependent_file_status",
    "notes",
)
MARKER_RESPONSE = (RESOLVED_STATUS, MARKER_ANSWER, DEFAULT_MARKER_PATH, "authorized")
LEDGER_RESPONSE = (RESOLVED_STATUS, LEDGER_ANSWER, LEDGER_EVIDENCE, "recorded")
PENDING_RESPONSE = (NOT_YET_ASKED, "", "", "not_finalized")
LEGACY_PROTECTED_PLACEHOLDER_REASONS = (
    "Protected retained path requires explicit owner authorization.",
    "Protected path is not retained by included modules; confirm deferral or skip.",
)
STATUS_DISPLAY = {
    NOT_YET_ASKED: "not yet asked",
    DEFERRED_STATUS: "asked and deferred",
    MANUAL_REVIEW_STATUS: "unavailable through current safe tooling / manual review required",
    RESOLVED_STATUS: "resolved",
}


class OwnerDecisionTemplate(TypedDict):
    """Static template describing one owner decision recorded before pruning."""

    key: str
    category: str
    question: str
    dependent_files: tuple[str, ...]


OWNER_DECISION_TEMPLATES: tuple[OwnerDecisionTemplate, ...] = (
    {
        "key": "manual.github.private_vulnerability_reporting",
        "category": "manual_github_setting",
        "question": (
            "Should private vulnerability reporting be enabled, left disabled, "
            "or marked not available?"
        ),
        "dependent_files": ("SECURITY.md",),
    },
    {
        "key": "manual.github.discussions",
        "category": "manual_github_setting",
        "question": "Should GitHub Discussions be enabled or left disabled?",
        "dependent_files": (".github/ISSUE_TEMPLATE/**",),
    },
    {
        "key": "manual.github.labels",
        "category": "manual_github_setting",
        "question": "Should template issue labels be used, remapped, or removed?",
        "dependent_files": (".github/ISSUE_TEMPLATE/**",),
    },
    {
        "key": "manual.github.default_branch",
        "category": "manual_github_setting",
        "question": "Should the recorded default branch be kept, renamed, or deferred?",
        "dependent_files": (".github/workflows/**", "README.md"),
    },
    {
        "key": "manual.github.branch_protection",
        "category": "manual_github_setting",
        "question": (
            "Should the default branch use a ruleset, classic branch protection, "
            "or no new protection?"
        ),
        "dependent_files": (".github/workflows/**",),
    },
    {
        "key": "policy.conduct_contact",
        "category": "maintainer_policy",
        "question": "Which contact path should CODE_OF_CONDUCT.md publish?",
        "dependent_files": ("CODE_OF_CONDUCT.md",),
    },
    {
        "key": "policy.security_reporting",
        "category": "maintainer_policy",
        "question": "Which vulnerability reporting channel should SECURITY.md publish?",
        "dependent_files": ("SECURITY.md",),
    },
    {
        "key": "policy.codeowners",
        "category": "maintainer_policy",
        "question": "Which CODEOWNERS owner or team should be used?",
        "dependent_files": (".github/CODEOWNERS",),
    },
    {
        "key": "policy.adoption_mode",
        "category": "maintainer_policy",
        "question": (
            "Are protected and template-derived files staying in minimal-preservation "
            "mode, or are path-scoped tailored opt-ins approved?"
        ),
        "dependent_files": ("template-derived governance and workflow files",),
    },
    {
        "key": "policy.ghes_host",
        "category": "maintainer_policy",
        "question": "Is there a GHES host override, or should github.com remain expected?",
        "dependent_files": ("repository URLs and GitHub API calls",),
    },
    {
        "key": MODULE_SELECTION_KEY,
        "category": "template_sync_state",
        "question": "Which manifest modules should this repository retain?",
        "dependent_files": (DEFAULT_MARKER_PATH,),
    },
    {
        "key": "structural.required_alignment",
        "category": "structural_alignment",
        "question": (
            "Which structural findings are required for adoption and which become "
            "post-adoption issues?"
        ),
        "dependent_files": ("selected module paths and validation commands",),
    },
)
QUESTION_KEY_PHRASES = (
    ("Which manifest modules", MODULE_SELECTION_KEY),
    ("Which contact path", "policy.conduct_contact"),
    ("Which vulnerability reporting channel", "policy.security_reporting"),
    ("Which CODEOWNERS owner", "policy.codeowners"),
    ("Should template issue labels", "manual.github.labels"),
    ("Should GitHub Discussions", "manual.github.discussions"),
    (
        "Should private vulnerability reporting",
        "manual.github.private_vulnerability_reporting",
    ),
    ("Should the default branch remain", "manual.github.default_branch"),
    ("Should the default branch use", "manual.github.branch_protection"),
    ("Is there a GHES host override", "policy.ghes_host"),
    ("Are any template-derived files explicitly approved", "policy.adoption_mode"),
    ("Which structural findings", "structural.required_alignment"),
)


class FirstAdoptionBootstrapError(RuntimeError):
    """Raised when the bootstrap command cannot safely complete."""


class ChecklistCleanupError(FirstAdoptionBootstrapError):
    """Report failed staging cleanup after a confirmed checklist write."""


@dataclass
class _ChecklistCleanupContext:
    """Keep safe secondary evidence within one command's write/report scope."""

    primary: BaseException | None = None
    message: str | None = None


class _ChecklistStaging:
    """Preserve the original exception when owned staging cleanup also fails."""

    def __init__(self, parent: Path, context: _ChecklistCleanupContext | None) -> None:
        """Create sibling staging and retain only the command-owned report carrier."""
        self.directory = tempfile.TemporaryDirectory(prefix=".bootstrap-", dir=parent)
        self.context = context
        self.committed = False

    def __enter__(self) -> str:
        """Return the private staging path under the standard directory contract."""
        return self.directory.__enter__()

    def __exit__(
        self,
        exception_type: type[BaseException] | None,
        primary: BaseException | None,
        traceback: TracebackType | None,
    ) -> Literal[False]:
        """Propagate the original graph, or report cleanup after a committed write."""
        try:
            self.directory.__exit__(exception_type, primary, traceback)
        except OSError as cleanup:
            summary = os_error_summary(cleanup)
            if primary is not None:
                message = f"Checklist staging cleanup also failed: {summary}"
                BaseException.add_note(primary, message)
                if self.context is not None:
                    self.context.primary = primary
                    self.context.message = message
                return False
            if self.committed:
                raise ChecklistCleanupError(
                    "The checklist write completed, but staging cleanup failed: " + summary
                ) from cleanup
            raise
        return False


def _format_checklist_failure(error: BaseException, context: _ChecklistCleanupContext) -> str:
    """Render only this call's safe cleanup context for its primary or known wrapper."""
    message = str(error)
    if (
        context.primary is not None
        and context.message is not None
        and (error is context.primary or error.__cause__ is context.primary)
    ):
        return message + "\n" + context.message
    return message


@dataclass(frozen=True)
class BootstrapInputs:
    """Repository facts and helper-rendered state used by the bootstrap report."""

    marker_path: Path
    manifest_path: Path
    marker_schema_path: Path
    manifest_schema_path: Path
    todo_path: Path
    journal_path: Path
    repo_root: Path
    marker_data: sync_candidates.MarkerData
    manifest_modules: frozenset[str]
    ledger_rows: tuple[sync_candidates.LedgerRow, ...]
    ledger_document: str
    discovery: sync_candidates.RepositoryDiscovery
    raw_state: first_adoption_state.FirstAdoptionState


@dataclass(frozen=True)
class BootstrapWriteResult:
    """Filesystem effects from an explicit bootstrap write run."""

    todo_status: str
    journal_status: str
    marker_status: str


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(
        description=(
            "Compose first-adoption preflight, journal, raw-state, marker, and "
            "validation-plan helpers into one safe bootstrap report."
        )
    )
    parser.add_argument(
        "--repo-root",
        default=None,
        help=(
            "Repository root. Defaults to the parent of the .template-sync directory "
            "that contains this script."
        ),
    )
    parser.add_argument(
        "--source-review-state-dir",
        type=Path,
        help="Read retained source-review tasks for this adopter from the selected directory.",
    )
    parser.add_argument(
        "--write",
        action="store_true",
        help=(
            "Create missing bootstrap-owned files. Existing checklist, journal, and "
            "marker content is preserved unless a narrower update flag is also used."
        ),
    )
    parser.add_argument(
        "--update-existing-todo-state",
        action="store_true",
        help=(
            "With --write, insert or refresh only the bootstrap-owned structured state "
            "block in an existing _TODO-repo-init.md while preserving Markdown notes "
            "outside the block."
        ),
    )
    parser.add_argument(
        "--write-draft-marker",
        action="store_true",
        help=(
            "With --write, create a missing draft .template-sync/marker.yml after "
            "schema and protected-decision integrity validation. Existing marker "
            "content is never overwritten."
        ),
    )
    parser.add_argument(
        "--draft-marker",
        choices=("auto", "always", "never"),
        default="auto",
        help=(
            "Control whether the report prints a draft marker. auto prints it when an "
            "existing marker retains template-sync support, or when no marker exists yet "
            "but a manifest is present. Default: auto."
        ),
    )
    parser.add_argument(
        "--source-repo",
        default=DEFAULT_SOURCE_REPO,
        help=f"Source repository URL for a new draft marker. Default: {DEFAULT_SOURCE_REPO}",
    )
    parser.add_argument(
        "--marker",
        default=DEFAULT_MARKER_PATH,
        help=f"Marker path relative to the repository root. Default: {DEFAULT_MARKER_PATH}",
    )
    parser.add_argument(
        "--manifest",
        default=DEFAULT_MANIFEST_PATH,
        help=f"Manifest path relative to the repository root. Default: {DEFAULT_MANIFEST_PATH}",
    )
    parser.add_argument(
        "--marker-schema",
        default=DEFAULT_MARKER_SCHEMA_PATH,
        help=(
            "Marker JSON Schema path relative to the repository root. "
            f"Default: {DEFAULT_MARKER_SCHEMA_PATH}"
        ),
    )
    parser.add_argument(
        "--manifest-schema",
        default=DEFAULT_MANIFEST_SCHEMA_PATH,
        help=(
            "Manifest JSON Schema path relative to the repository root. "
            f"Default: {DEFAULT_MANIFEST_SCHEMA_PATH}"
        ),
    )
    parser.add_argument(
        "--todo-file",
        default=sync_candidates.DEFAULT_TODO_PATH,
        help=(
            "First-adoption checklist path relative to the repository root. "
            f"Default: {sync_candidates.DEFAULT_TODO_PATH}"
        ),
    )
    parser.add_argument(
        "--journal-path",
        default=first_adoption_state.DEFAULT_ADOPTION_JOURNAL_PATH,
        help=(
            "Adoption difficulties journal path relative to the repository root. "
            f"Default: {first_adoption_state.DEFAULT_ADOPTION_JOURNAL_PATH}"
        ),
    )
    parser.add_argument(
        "--adoption-mode",
        choices=("minimal-preservation", "tailored"),
        default=DEFAULT_ADOPTION_MODE,
        help="Default adoption mode to show in the generated ledger.",
    )
    parser.add_argument(
        "--include-github-metadata",
        action="store_true",
        help=(
            "Opt in to the same read-only GitHub metadata discovery used by "
            "generate_sync_candidates.py --preflight."
        ),
    )
    sync_candidates.add_github_settings_evidence_argument(parser)
    parser.add_argument(
        "--github-api-base",
        default=None,
        metavar="URL",
        help=(
            "GitHub REST endpoint for --include-github-metadata, or local GitHub "
            "Enterprise Server target identification with --github-settings-evidence-stdin."
        ),
    )
    parser.add_argument(
        "--full-state",
        action="store_true",
        help="List every raw first-adoption state entry instead of bounded samples.",
    )
    parser.add_argument(
        "--max-command-length",
        type=int,
        default=first_adoption_checks.DEFAULT_MAX_COMMAND_LENGTH,
        help=(
            "Maximum formatted command length to use when surfacing the runnable "
            "first-adoption validation plan."
        ),
    )
    return parser.parse_args(argv)


def state_block_text(state: dict[str, Any]) -> str:
    """Return the hidden, machine-readable bootstrap state block."""
    first_adoption_state.privacy_checkpoint(state)
    try:
        state_text = json.dumps(state, indent=2)
    except (ValueError, RecursionError) as error:
        raise FirstAdoptionBootstrapError(
            f"Bootstrap state block is not valid JSON: {error}"
        ) from error
    state_text = state_text.replace("<", r"\u003c").replace(">", r"\u003e")
    return f"{BOOTSTRAP_STATE_BEGIN}\n{state_text}\n{BOOTSTRAP_STATE_END}"


def find_existing_state(text: str) -> ExistingBootstrapState:
    """Return the parsed bootstrap-owned state block from ``text`` when present."""
    try:
        return first_adoption_state.find_bootstrap_state(text)
    except first_adoption_state.BootstrapStateError as error:
        raise FirstAdoptionBootstrapError(str(error)) from error


def normalize_decision(raw_decision: dict[str, Any]) -> dict[str, Any]:
    """Return one state decision with stable required keys."""
    key = raw_decision.get("key")
    category = raw_decision.get("category")
    question = raw_decision.get("question")
    if not isinstance(key, str) or not key:
        raise FirstAdoptionBootstrapError("Every bootstrap decision must define a string key.")
    if not isinstance(category, str) or not category:
        raise FirstAdoptionBootstrapError(
            f"Bootstrap decision {key} must define a string category."
        )
    if not isinstance(question, str) or not question:
        raise FirstAdoptionBootstrapError(
            f"Bootstrap decision {key} must define a string question."
        )

    status = raw_decision.get("status", NOT_YET_ASKED)
    if not isinstance(status, str) or (
        status not in UNRESOLVED_STATUSES and status != RESOLVED_STATUS
    ):
        raise FirstAdoptionBootstrapError(
            f"Bootstrap decision {key} has unsupported status: {status!r}"
        )

    raw_dependent_files = raw_decision.get("dependent_files", [])
    if not is_string_list(raw_dependent_files):
        raise FirstAdoptionBootstrapError(
            f"Bootstrap decision {key} dependent_files must be a string list."
        )

    decision = {
        "key": key,
        "category": category,
        "question": question,
        "status": status,
        "answer": raw_decision.get("answer", ""),
        "evidence": raw_decision.get("evidence", ""),
        "owner": raw_decision.get("owner", ""),
        "updated_utc": raw_decision.get("updated_utc", ""),
        "dependent_files": raw_dependent_files,
        "dependent_file_status": raw_decision.get("dependent_file_status", "not_finalized"),
        "notes": raw_decision.get("notes", ""),
    }
    decision.update((name, value) for name, value in raw_decision.items() if name not in decision)
    return decision


def decision_by_key(
    state: dict[str, Any], *, preserve_raw: bool = False
) -> dict[str, dict[str, Any]]:
    """Validate and index decisions, optionally keeping omitted fields omitted."""
    first_adoption_state.privacy_checkpoint(state)
    raw_decisions = state.get("decisions", [])
    if not isinstance(raw_decisions, list):
        raise FirstAdoptionBootstrapError("Bootstrap state decisions must be a list.")

    decisions: dict[str, dict[str, Any]] = {}
    for raw_decision in cast(list[object], raw_decisions):
        if not isinstance(raw_decision, dict):
            raise FirstAdoptionBootstrapError("Every bootstrap decision must be a mapping.")
        raw = cast(dict[str, Any], raw_decision)
        decision = normalize_decision(raw)
        key = decision["key"]
        if key in decisions:
            raise FirstAdoptionBootstrapError(f"Duplicate bootstrap decision key: {key}")
        decisions[key] = raw if preserve_raw else decision
    return decisions


def protected_decision_key(path: str) -> str:
    """Return the stable state key for a protected-file authorization question."""
    return f"{PROTECTED_CATEGORY}:{path}"


def is_protected_decision_record(decision: dict[str, Any]) -> bool:
    """Identify a protected record even when a maintainer has edited its key or category."""
    key = cast(str, decision["key"])
    category = cast(str, decision["category"])
    return category == PROTECTED_CATEGORY or key.startswith(f"{PROTECTED_CATEGORY}:")


def group_protected_rows(
    ledger_rows: tuple[sync_candidates.LedgerRow, ...],
) -> dict[str, list[sync_candidates.LedgerRow]]:
    """Group protected rows by their exact path, retaining source order."""
    groups: dict[str, list[sync_candidates.LedgerRow]] = {}
    for row in ledger_rows:
        if row.protected_file == "Yes":
            groups.setdefault(row.path, []).append(row)
    return groups


def protected_question_prefix(path: str) -> str:
    """Return the path-specific part of a generated authorization question."""
    return f"Does the maintainer authorize the selected action for {path}? "


def protected_question(
    path: str,
    rows: list[sync_candidates.LedgerRow],
    *,
    markdown: bool = False,
) -> str:
    """Describe every row that contributes to an authorization question."""
    return protected_question_from_details(
        path,
        [(row.decision, row.adoption_mode, row.reason) for row in rows],
        markdown=markdown,
    )


def protected_question_from_details(
    path: str, rows: list[tuple[str, str, str]], *, markdown: bool = False
) -> str:
    """Share exact question construction with obsolete-record recognition."""
    display = decision_code_span if markdown else str
    prefix = protected_question_prefix(display(path))
    if len(rows) == 1:
        decision, mode, reason = rows[0]
        if not markdown:
            return f"{prefix}{PROTECTED_SINGLE_ROW}{decision}."
        return (
            f"{prefix}{PROTECTED_SINGLE_ROW}{display(decision)}; "
            f"adoption mode: {display(mode)}; reason: {display(reason)}"
        )
    details = PROTECTED_ROW_SEPARATOR.join(
        f"{display(decision)}{PROTECTED_ROW_MODE}{display(mode)}"
        f"{PROTECTED_ROW_REASON}{display(reason)})"
        for decision, mode, reason in rows
    )
    return f"{prefix}{PROTECTED_MULTIPLE_ROWS}{details}."


def module_answer(modules: frozenset[str]) -> str:
    """Format the marker's sorted, unique module selection."""
    return MODULE_ANSWER_PREFIX + ", ".join(sorted(modules)) if modules else EMPTY_MODULE_ANSWER


def protected_marker_resolved_paths(
    marker_data: sync_candidates.MarkerData,
) -> frozenset[str]:
    """Return protected paths with complete marker authorization state."""
    resolved_paths: set[str] = set()
    for protected_decision in marker_data.protected_decisions:
        if (
            sync_candidates.protected_decision_authorization_status(protected_decision)
            == "authorized"
        ):
            resolved_paths.add(protected_decision.path)
    return frozenset(resolved_paths)


def default_decision(
    *,
    key: str,
    category: str,
    question: str,
    dependent_files: tuple[str, ...],
    dependent_file_status: str = "not_finalized",
) -> dict[str, Any]:
    """Return one unresolved decision record with durable answer/evidence fields."""
    return {
        "key": key,
        "category": category,
        "question": question,
        "status": NOT_YET_ASKED,
        "answer": "",
        "evidence": "",
        "owner": "",
        "updated_utc": "",
        "dependent_files": list(dependent_files),
        "dependent_file_status": dependent_file_status,
        "notes": "",
    }


def default_bootstrap_state(
    *,
    ledger_rows: tuple[sync_candidates.LedgerRow, ...],
    marker_data: sync_candidates.MarkerData,
    marker_present: bool = False,
) -> dict[str, Any]:
    """Return the bootstrap-owned durable state contract for a first run."""
    decisions: list[dict[str, Any]] = []
    for template in OWNER_DECISION_TEMPLATES:
        decision = default_decision(
            key=template["key"],
            category=template["category"],
            question=template["question"],
            dependent_files=tuple(template["dependent_files"]),
        )
        if template["key"] == MODULE_SELECTION_KEY and (
            marker_present or marker_data.included_modules
        ):
            decision["status"] = RESOLVED_STATUS
            decision["answer"] = module_answer(marker_data.included_modules)
            decision["evidence"] = DEFAULT_MARKER_PATH
            decision["dependent_file_status"] = "recorded"
        decisions.append(decision)

    marker_resolved_paths = protected_marker_resolved_paths(marker_data)
    for path, rows in group_protected_rows(ledger_rows).items():
        decision = default_decision(
            key=protected_decision_key(path),
            category=PROTECTED_CATEGORY,
            question=protected_question(path, rows),
            dependent_files=(path,),
        )
        if all(row.requires_maintainer_decision == "No" for row in rows):
            response = MARKER_RESPONSE if path in marker_resolved_paths else LEDGER_RESPONSE
            decision.update(zip(RESPONSE_FIELDS, response, strict=True))
        decisions.append(decision)

    decisions.append(first_adoption_state.default_privacy_checkpoint())
    return {
        "schema_version": BOOTSTRAP_STATE_SCHEMA_VERSION,
        "state_owner": "bootstrap_first_adoption.py",
        "contract": {
            "description": (
                "Tools parse only this JSON block between exact bootstrap delimiters. "
                "Markdown checkboxes and prose outside the block are not structured state."
            ),
            "resolved_status": RESOLVED_STATUS,
            "unresolved_statuses": sorted(UNRESOLVED_STATUSES),
            "required_decision_fields": list(DECISION_FIELDS),
        },
        "decisions": decisions,
    }


def generated_answer_evidence(decision: dict[str, Any]) -> str | None:
    """Identify a refreshable answer and its original generated evidence."""
    answer = decision["answer"]
    if not isinstance(answer, str):
        return None
    if decision["key"] == MODULE_SELECTION_KEY:
        if answer == "":
            return ""
        if answer == EMPTY_MODULE_ANSWER:
            return DEFAULT_MARKER_PATH
        match = MODULE_ANSWER_PATTERN.fullmatch(answer)
        if match is not None:
            modules = match["modules"].split(", ")
            if modules != ["none"] and modules == sorted(set(modules)):
                return DEFAULT_MARKER_PATH
    elif decision["category"] == PROTECTED_CATEGORY:
        return {
            "": "",
            MARKER_ANSWER: DEFAULT_MARKER_PATH,
            LEDGER_ANSWER: LEDGER_EVIDENCE,
        }.get(answer)
    return None


def is_obsolete_generated_decision(decision: dict[str, Any]) -> bool:
    """Recognize complete obsolete records with an exact generated question form."""
    prefix = f"{PROTECTED_CATEGORY}:"
    key = decision["key"]
    if not key.startswith(prefix) or decision["category"] != PROTECTED_CATEGORY:
        return False
    path = key[len(prefix) :]
    if (
        not path
        or decision.get("dependent_files") != [path]
        or not is_protected_manifest_pattern(path.removesuffix("/"))
    ):
        return False
    if set(decision) != set(DECISION_FIELDS):
        return False
    if any(decision[field] != "" for field in ("owner", "updated_utc", "notes")):
        return False

    question = decision["question"]
    response = tuple(decision[field] for field in RESPONSE_FIELDS)
    prefix = protected_question_prefix(path)
    single_prefix = prefix + PROTECTED_SINGLE_ROW
    if question.startswith(single_prefix):
        return matches_generated_single_row(path, question[len(single_prefix) :], response)
    ordered_prefix = prefix + PROTECTED_MULTIPLE_ROWS
    return question.startswith(ordered_prefix) and matches_generated_ordered_rows(
        path, question[len(ordered_prefix) :], response
    )


def matches_generated_single_row(path: str, detail: str, response: tuple[object, ...]) -> bool:
    """Recognize a fixed question paired with a response its writer could emit."""
    if not detail.endswith("."):
        return False
    decision = detail[:-1]
    if decision in PROTECTED_LEDGER_DECISIONS:
        return response == PENDING_RESPONSE
    if decision.startswith(PROTECTED_MARKER_DECISION_PREFIX):
        if path.endswith("/"):
            return False
        action = decision[len(PROTECTED_MARKER_DECISION_PREFIX) :]
        # Without the source entries, a wildcard action list cannot establish
        # that the writer had the matching paths needed to produce the list.
        if action not in PROTECTED_MARKER_ACTIONS:
            return False
        if action in {"DEFER", "PROTECTED-REVIEW"}:
            return response == PENDING_RESPONSE
        if action == "SKIP":
            return response == LEDGER_RESPONSE
        # The same wildcard question can be generated with either exact marker
        # authorization or ledger-only resolution. Preserve that ambiguity.
        return not has_wildcard(path) and response == MARKER_RESPONSE
    # The old reason was unbounded persisted text. Only these exact static
    # branches can be recognized after their ledger inputs have been removed.
    return response == PENDING_RESPONSE and any(
        detail == f"needs maintainer decision; adoption mode: {mode}; reason: {reason}"
        for mode in ("minimal-preservation", "tailored")
        for reason in LEGACY_PROTECTED_PLACEHOLDER_REASONS
    )


def is_generated_ordered_decision(decision: str) -> bool:
    """Recognize emitted decision labels and the required raw SKIP/DEFER forms."""
    return bool(infer_ordered_row_requirements(decision))


def infer_ordered_row_requirements(decision: str) -> frozenset[bool]:
    """Return possible requiring-row states; preserve raw legacy uncertainty."""
    if decision in PROTECTED_LEDGER_DECISIONS:
        return frozenset({True})
    if decision in {"SKIP", "DEFER"}:
        return frozenset({False, True})
    if not decision.startswith(PROTECTED_MARKER_DECISION_PREFIX):
        return frozenset()
    actions = decision[len(PROTECTED_MARKER_DECISION_PREFIX) :].split(", ")
    if not all(action in PROTECTED_MARKER_ACTIONS for action in actions):
        return frozenset()
    return frozenset({any(action in {"DEFER", "PROTECTED-REVIEW"} for action in actions)})


def matches_generated_ordered_rows(path: str, detail: str, response: tuple[object, ...]) -> bool:
    """Recognize the whole writer form without inventing removed row boundaries.

    Row fields are not escaped, and reasons are unrestricted. Two rows can
    reconstruct a longer question because later row-like text can be reason text.
    Nonempty modes can also contain later delimiter-like text.
    This establishes form membership, not historical authorship or row identity.
    """
    if response not in (PENDING_RESPONSE, MARKER_RESPONSE, LEDGER_RESPONSE):
        return False
    if path.endswith("/") and response == MARKER_RESPONSE:
        return False
    if not detail.endswith(")."):
        return False
    text = detail[:-2]
    first_mode = text.find(PROTECTED_ROW_MODE, 1)
    if first_mode < 0:
        return False
    first_requirements = infer_ordered_row_requirements(text[:first_mode])
    if not first_requirements:
        return False
    first_reason = text.find(PROTECTED_ROW_REASON, first_mode + len(PROTECTED_ROW_MODE) + 1)
    if first_reason < 0:
        return False
    # Unescaped modes can contain earlier reason delimiters. The final delimiter
    # supplies a complete second-row witness without searching each suffix again.
    last_reason = text.rfind(PROTECTED_ROW_REASON)
    expected = protected_question_prefix(path) + PROTECTED_MULTIPLE_ROWS + detail
    for row_start in PROTECTED_ORDERED_ROW_START.finditer(
        text, first_reason + len(PROTECTED_ROW_REASON)
    ):
        second_requirements = infer_ordered_row_requirements(row_start["decision"])
        if not second_requirements or last_reason <= row_start.end():
            continue
        compatible = (
            True in first_requirements or True in second_requirements
            if response == PENDING_RESPONSE
            else False in first_requirements and False in second_requirements
        )
        if not compatible:
            continue
        rows = [
            (
                text[:first_mode],
                text[first_mode + len(PROTECTED_ROW_MODE) : first_reason],
                text[first_reason + len(PROTECTED_ROW_REASON) : row_start.start()],
            ),
            (
                row_start["decision"],
                text[row_start.end() : last_reason],
                text[last_reason + len(PROTECTED_ROW_REASON) :],
            ),
        ]
        return protected_question_from_details(path, rows) == expected
    return False


def merge_bootstrap_state(
    default_state: dict[str, Any],
    existing_state: dict[str, Any] | None,
) -> dict[str, Any]:
    """Merge existing answers into the current default state contract."""
    if existing_state is None:
        return default_state

    default_decisions = decision_by_key(default_state)
    existing_decisions = decision_by_key(existing_state, preserve_raw=True)
    merged_decisions: list[dict[str, Any]] = []
    for key, default_decision_record in default_decisions.items():
        existing_decision = existing_decisions.pop(key, None)
        if existing_decision is None:
            merged_decisions.append(default_decision_record)
            continue
        if key == first_adoption_state.PRIVACY_KEY:
            merged_decisions.append(existing_decision)
            continue
        merged = normalize_decision(existing_decision)
        for field_name in ("key", "category", "question"):
            merged[field_name] = default_decision_record[field_name]
        generated_evidence = generated_answer_evidence(merged)
        if generated_evidence is not None and merged["status"] not in EXPLICIT_UNRESOLVED_STATUSES:
            merged.update(
                (name, default_decision_record[name])
                for name in RESPONSE_FIELDS
                if name != "evidence" or merged[name] in ("", generated_evidence)
            )
        merged_decisions.append(normalize_decision(merged))

    for leftover_key in sorted(existing_decisions):
        leftover = existing_decisions[leftover_key]
        if is_protected_decision_record(leftover):
            if not is_obsolete_generated_decision(leftover):
                merged_decisions.append(dict(leftover))
        else:
            merged_decisions.append(normalize_decision(leftover))

    merged_state = dict(default_state)
    merged_state.update(
        (name, value) for name, value in existing_state.items() if name not in merged_state
    )
    merged_state["decisions"] = merged_decisions
    return merged_state


def replace_or_append_state_block(
    text: str, state: dict[str, Any], *, existing: ExistingBootstrapState | None = None
) -> str:
    """Insert or replace only the bootstrap-owned hidden state block."""
    # The parser recognizes LF boundaries. Present lone CR as LF without changing offsets.
    parser_text = re.sub(r"\r(?!\n)", "\n", text)
    if existing is None:
        existing = find_existing_state(parser_text)
    if existing.start is None or existing.end is None:
        ending = re.search(r"\r\n|\n|\r", text)
        newline = ending[0] if ending else "\n"
        normalized = parser_text.replace("\r\n", "\n")
        trailing_newlines = len(normalized) - len(normalized.rstrip("\n"))
        separator = newline * max(0, 2 - trailing_newlines)
        section = bootstrap_contract_section(state).replace("\n", newline)
        return text + separator + section + newline

    block = state_block_text(state)
    if parser_text[existing.start : existing.end].replace("\r\n", "\n") == block:
        return text
    original_block = text[existing.start : existing.end]
    ending = re.search(r"\r\n|\n|\r", original_block)
    newline = ending[0] if ending else "\n"
    return text[: existing.start] + block.replace("\n", newline) + text[existing.end :]


def bootstrap_contract_section(state: dict[str, Any]) -> str:
    """Return the visible TODO contract note plus hidden structured state."""
    return "\n".join(
        [
            "## Bootstrap Durable State Contract",
            "",
            (
                "The hidden JavaScript Object Notation (JSON) block below is the "
                "bootstrap-owned durable state. Set `schema_version` to the JSON integer `1`. "
                "Use unique field names within each object. "
                "Refresh preserves free-form Markdown outside the block "
                "and extension fields at the top level and on each decision."
            ),
            "",
            (
                "Record the maintainer answer and evidence before marking a manual decision "
                "`resolved`. Refresh keeps maintainer answers and annotations. Decisions "
                "marked `asked_and_deferred` or `unavailable_manual_review_required` "
                "stay unresolved and keep their recorded responses. Set the status to "
                "`not_yet_asked` to refresh eligible generated responses or empty answers "
                "from the current marker and ledger."
            ),
            "",
            ("Refresh removes an obsolete protected decision only when all these conditions hold:"),
            "",
            "- The complete record is recognizable as tool-generated.",
            "- The record has no maintainer annotations.",
            "- The record has no extensions.",
            "",
            (
                "The report lists preserved obsolete records for manual review. "
                "Protected file writes require separate per-path authorization."
            ),
            "",
            state_block_text(state),
        ]
    )


def format_bootstrap_todo(
    discovery: sync_candidates.RepositoryDiscovery,
    marker_data: sync_candidates.MarkerData,
    state: dict[str, Any],
    *,
    github_settings_evidence: sync_candidates.JsonObject | None = None,
) -> str:
    """Return the proposed ``_TODO-repo-init.md`` with structured bootstrap state."""
    return "\n\n".join(
        [
            sync_candidates.format_todo_starter(
                discovery,
                marker_data,
                bootstrap_state=state,
                github_settings_evidence=github_settings_evidence,
            ),
            first_adoption_state.format_privacy_checkpoint(state),
            bootstrap_contract_section(state),
        ]
    )


def read_existing_todo_state(
    todo_path: Path,
) -> tuple[str | None, ExistingBootstrapState]:
    """Return existing checklist text and parsed bootstrap state details."""
    # Reject symlinks before the existence check: Path.exists() follows symlinks,
    # so a broken symlink would otherwise read as "missing" instead of being flagged
    # (write mode refuses symlinks at this path), matching write_todo_if_requested.
    if todo_path.is_symlink():
        raise FirstAdoptionBootstrapError(
            f"First-adoption checklist `{todo_path.name}` is a symlink; "
            "replace it with a regular file or remove it before bootstrapping."
        )
    if not todo_path.exists():
        return None, ExistingBootstrapState(state=None, start=None, end=None)
    if not todo_path.is_file():
        raise FirstAdoptionBootstrapError(
            f"First-adoption checklist exists but is not a regular file: {todo_path.name}"
        )
    try:
        text = todo_path.read_text(encoding="utf-8", newline="")
    except OSError as error:
        raise FirstAdoptionBootstrapError(
            f"Unable to read {todo_path.name}: {os_error_summary(error)}"
        ) from error
    except UnicodeDecodeError as error:
        raise FirstAdoptionBootstrapError(f"{todo_path.name} must be encoded as UTF-8.") from error
    return text, find_existing_state(text)


def load_bootstrap_inputs(
    *,
    repo_root: Path,
    marker_path: Path,
    manifest_path: Path,
    marker_schema_path: Path,
    manifest_schema_path: Path,
    todo_path: Path,
    journal_path: Path,
    adoption_mode: str,
    include_github_metadata: bool,
    github_api_base: str | None,
    existing_todo_text: str | None,
    existing_state: ExistingBootstrapState,
) -> BootstrapInputs:
    """Load existing helper state for the bootstrap report."""
    marker_data, manifest_modules, mappings = sync_candidates.load_preflight_inputs(
        repo_root=repo_root,
        marker_path=marker_path,
        manifest_path=manifest_path,
        marker_schema_path=marker_schema_path,
        manifest_schema_path=manifest_schema_path,
    )
    todo_items = sync_candidates.parse_todo_items(existing_todo_text or "")
    ledger_rows = sync_candidates.build_adoption_ledger_rows(
        marker_data=marker_data,
        manifest_modules=manifest_modules,
        mappings=mappings,
        todo_items=todo_items,
        todo_path=todo_path,
        repo_root=repo_root,
        default_adoption_mode=adoption_mode,
    )
    ledger_document = sync_candidates.format_adoption_ledger(
        marker_path=marker_path,
        manifest_path=manifest_path,
        todo_path=todo_path,
        repo_root=repo_root,
        marker_data=marker_data,
        rows=ledger_rows,
        default_adoption_mode=adoption_mode,
        privacy_section=first_adoption_state.format_privacy_checkpoint(existing_state.state),
    )
    discovery = sync_candidates.discover_repository_state(
        repo_root=repo_root,
        marker_path=marker_path,
        todo_path=todo_path,
        include_github_metadata=include_github_metadata,
        github_api_base=github_api_base,
    )
    raw_state = first_adoption_state.inspect_first_adoption_state(
        repo_root=repo_root,
        marker_path=marker_path,
        todo_path=todo_path,
        journal_path=journal_path,
    )
    return BootstrapInputs(
        marker_path=marker_path,
        manifest_path=manifest_path,
        marker_schema_path=marker_schema_path,
        manifest_schema_path=manifest_schema_path,
        todo_path=todo_path,
        journal_path=journal_path,
        repo_root=repo_root,
        marker_data=marker_data,
        manifest_modules=manifest_modules,
        ledger_rows=ledger_rows,
        ledger_document=ledger_document,
        discovery=discovery,
        raw_state=raw_state,
    )


def draft_marker_document(
    *,
    source_repo: str,
    manifest_modules: frozenset[str],
    existing_marker_data: sync_candidates.MarkerData,
) -> dict[str, Any]:
    """Return a schema-valid draft marker document for pre-pruning state."""
    included_modules = (
        existing_marker_data.included_modules
        if existing_marker_data.included_modules
        else manifest_modules
    )
    return {
        "template_sync": {
            "source_repo": source_repo,
            "included_modules": sorted(included_modules),
        }
    }


def validate_marker_document(
    marker_document: dict[str, Any],
    *,
    marker_path: Path,
    marker_schema_path: Path,
    repo_root: Path,
) -> None:
    """Validate the formatted marker schema and protected-decision integrity."""
    validate_marker_yaml_text(
        format_marker_yaml(marker_document),
        repo_root=repo_root,
        marker_path=repository_relative_path(marker_path, repo_root),
        marker_schema_path=repository_relative_path(marker_schema_path, repo_root),
    )


def should_print_draft_marker(
    *,
    mode: str,
    marker_path: Path,
    marker_data: sync_candidates.MarkerData,
    manifest_path: Path,
) -> bool:
    """Return whether the report should include a draft marker preview."""
    if mode == "always":
        return True
    if mode == "never":
        return False
    if not marker_path.exists():
        return manifest_path.exists()
    return "template-sync-support" in marker_data.included_modules


def write_draft_marker_if_requested(
    *,
    marker_path: Path,
    marker_text: str,
    repo_root: Path,
    write: bool,
    write_draft_marker: bool,
) -> str:
    """Create a missing draft marker only when the explicit marker flag is used."""
    marker_relative = repository_relative_path(marker_path, repo_root)
    if not write:
        return "not written; default mode is read-only"
    if not write_draft_marker:
        return "not written; --write-draft-marker was not selected"
    if marker_path.exists() or marker_path.is_symlink():
        if marker_path.is_file() and not marker_path.is_symlink():
            try:
                existing_text = marker_path.read_text(encoding="utf-8")
            except OSError as error:
                raise FirstAdoptionBootstrapError(
                    f"Unable to read existing marker {marker_relative}: {os_error_summary(error)}"
                ) from error
            if existing_text == marker_text:
                return "unchanged; existing marker already matches the validated draft"
        raise FirstAdoptionBootstrapError(
            f"Refusing to overwrite existing marker `{marker_relative}`. "
            "Edit or validate the existing marker instead."
        )
    try:
        write_repository_relative_file_bytes(
            repo_root,
            marker_relative,
            marker_text.encode("utf-8"),
            field_name="marker path",
        )
    except (OSError, TemplateSyncMaterializationError) as error:
        if isinstance(error, OSError):
            error_summary = os_error_summary(error)
        else:
            error_summary = str(error)
        raise FirstAdoptionBootstrapError(
            f"Unable to write draft marker {marker_relative}: {error_summary}"
        ) from error
    return "created from validated draft marker"


def persist_checklist(
    todo_path: Path,
    text: str,
    *,
    expected_text: str | None,
    _cleanup_context: _ChecklistCleanupContext | None = None,
) -> None:
    """Stage the bytes beside the checklist and replace it only after a full write."""
    staging_context = _ChecklistStaging(todo_path.parent, _cleanup_context)
    with staging_context as staging:
        # Regular creation honors the umask; staging keeps the bytes private.
        pending_path = Path(staging) / "state"
        pending_path.write_text(text, encoding="utf-8", newline="")
        if todo_path.is_symlink():
            raise FirstAdoptionBootstrapError(f"Checklist became a symlink: {todo_path.name}")
        current_mode: int | None = None
        try:
            current_mode = todo_path.stat().st_mode
            if not stat.S_ISREG(current_mode):
                raise FirstAdoptionBootstrapError(
                    f"Checklist is no longer a regular file: {todo_path.name}"
                )
            current_bytes = todo_path.read_bytes()
        except FileNotFoundError:
            current_bytes = None
        expected_bytes = expected_text.encode("utf-8") if expected_text is not None else None
        if current_bytes != expected_bytes:
            raise FirstAdoptionBootstrapError(
                f"Checklist changed during bootstrap: {todo_path.name}. Review it and retry."
            )
        if expected_text is not None and current_mode is not None:
            pending_path.chmod(stat.S_IMODE(current_mode))
        os.replace(pending_path, todo_path)
        staging_context.committed = True


def write_todo_if_requested(
    *,
    todo_path: Path,
    todo_text: str,
    existing_todo_text: str | None,
    merged_state: dict[str, Any],
    repo_root: Path,
    write: bool,
    update_existing_todo_state: bool,
    existing_state: ExistingBootstrapState | None = None,
    _cleanup_context: _ChecklistCleanupContext | None = None,
) -> str:
    """Create or update the checklist only through documented safe paths."""
    todo_relative = repository_relative_path(todo_path, repo_root)
    if not write:
        return "not written; default mode is read-only"
    if todo_path.is_symlink():
        raise FirstAdoptionBootstrapError(
            f"Refusing to write checklist `{todo_relative}` because it is a symlink. "
            "Replace it with a regular file or remove it before writing."
        )
    if existing_todo_text is None:
        if todo_path.exists() and not update_existing_todo_state:
            return "unchanged; existing checklist content was preserved"
        try:
            todo_path.parent.mkdir(parents=True, exist_ok=True)
            persist_checklist(
                todo_path, todo_text + "\n", expected_text=None, _cleanup_context=_cleanup_context
            )
        except OSError as error:
            raise FirstAdoptionBootstrapError(
                f"Unable to write checklist {todo_relative}: {os_error_summary(error)}"
            ) from error
        return "created"
    if not update_existing_todo_state:
        return "unchanged; existing checklist content was preserved"
    try:
        updated_text = replace_or_append_state_block(
            existing_todo_text, merged_state, existing=existing_state
        )
        if updated_text == existing_todo_text:
            return "unchanged; structured state block was already current"
        persist_checklist(
            todo_path,
            updated_text,
            expected_text=existing_todo_text,
            _cleanup_context=_cleanup_context,
        )
    except OSError as error:
        raise FirstAdoptionBootstrapError(
            f"Unable to update checklist {todo_relative}: {os_error_summary(error)}"
        ) from error
    return "updated bootstrap-owned structured state block only"


def write_journal_if_requested(
    *,
    repo_root: Path,
    journal_path: Path,
    write: bool,
) -> str:
    """Create the adoption difficulties journal only when requested."""
    if not write:
        return "not written; default mode is read-only"
    template_path = resolve_safe_repository_target_path(
        repo_root,
        initialize_adoption_journal.DEFAULT_JOURNAL_TEMPLATE_PATH,
        field_name="journal scaffold path",
    )
    result = initialize_adoption_journal.create_adoption_journal(
        repo_root=repo_root,
        journal_path=journal_path,
        template_path=template_path,
    )
    return "created" if result.created else "unchanged; existing journal content was preserved"


def perform_writes(
    *,
    inputs: BootstrapInputs,
    todo_text: str,
    existing_todo_text: str | None,
    merged_state: dict[str, Any],
    marker_text: str | None,
    write: bool,
    update_existing_todo_state: bool,
    write_draft_marker: bool,
    existing_state: ExistingBootstrapState,
    _cleanup_context: _ChecklistCleanupContext | None = None,
) -> BootstrapWriteResult:
    """Apply explicit write-mode changes and return their statuses."""
    try:
        todo_status = write_todo_if_requested(
            todo_path=inputs.todo_path,
            todo_text=todo_text,
            existing_todo_text=existing_todo_text,
            merged_state=merged_state,
            repo_root=inputs.repo_root,
            write=write,
            update_existing_todo_state=update_existing_todo_state,
            existing_state=existing_state,
            _cleanup_context=_cleanup_context,
        )
    except ChecklistCleanupError as error:
        raise FirstAdoptionBootstrapError(
            f"{error}. Journal and marker writes were not attempted."
        ) from error
    journal_status = write_journal_if_requested(
        repo_root=inputs.repo_root,
        journal_path=inputs.journal_path,
        write=write,
    )
    if marker_text is None:
        marker_status = "not applicable; draft marker preview was not requested"
    else:
        marker_status = write_draft_marker_if_requested(
            marker_path=inputs.marker_path,
            marker_text=marker_text,
            repo_root=inputs.repo_root,
            write=write,
            write_draft_marker=write_draft_marker,
        )
    return BootstrapWriteResult(
        todo_status=todo_status,
        journal_status=journal_status,
        marker_status=marker_status,
    )


def partition_report_decisions(
    state: dict[str, Any],
    ledger_rows: tuple[sync_candidates.LedgerRow, ...],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Separate obsolete protected records from current answers and questions."""
    active: list[dict[str, Any]] = []
    resolved: list[dict[str, Any]] = []
    obsolete: list[dict[str, Any]] = []
    current_keys = {protected_decision_key(path) for path in group_protected_rows(ledger_rows)}
    for key, decision in sorted(decision_by_key(state).items()):
        if key == first_adoption_state.PRIVACY_KEY:
            continue
        if is_protected_decision_record(decision) and key not in current_keys:
            obsolete.append(decision)
        elif decision["status"] == RESOLVED_STATUS:
            resolved.append(decision)
        else:
            active.append(decision)
    return active, resolved, obsolete


def format_decision_list(decisions: list[dict[str, Any]]) -> str:
    """Render decision records as Markdown bullets."""
    if not decisions:
        return "- None"

    lines: list[str] = []
    for decision in decisions:
        dependent_files = ", ".join(
            decision_code_span(path) for path in decision["dependent_files"]
        )
        status = STATUS_DISPLAY.get(decision["status"], decision["status"])
        answer = decision["answer"] if decision["answer"] != "" else "[record answer]"
        evidence = decision["evidence"] if decision["evidence"] != "" else "[record evidence]"
        lines.append(
            f"- {decision_code_span(decision['key'])} ({decision_code_span(decision['category'])}): "
            f"{decision_code_span(decision['question'])} "
            f"Status: `{status}`; dependent files/settings: {dependent_files or '`none`'}; "
            f"dependent-file status: {decision_code_span(decision['dependent_file_status'])}; "
            f"answer field: {decision_code_span(answer)}; "
            f"evidence field: {decision_code_span(evidence)}."
        )
    return "\n".join(lines)


def decision_code_span(value: object) -> str:
    """Display a recorded value as single-line Markdown without raw control characters."""
    text = value if isinstance(value, str) else json.dumps(value)
    if text == "":
        return sync_candidates.checklist_literal(text)
    printable = "".join(char if char.isprintable() else ascii(char)[1:-1] for char in text)
    return sync_candidates.markdown_code_span(printable, table_cell=False)


def format_filtered_protected_questions(
    *,
    ledger_rows: tuple[sync_candidates.LedgerRow, ...],
    state: dict[str, Any],
) -> str:
    """Render one prompt or suppressed entry for each protected path."""
    groups = group_protected_rows(ledger_rows)
    if not groups:
        return sync_candidates.format_protected_authorization_questions(ledger_rows)

    decisions = decision_by_key(state)
    lines: list[str] = []
    suppressed_paths: list[str] = []
    for path, rows in groups.items():
        status = decisions[protected_decision_key(path)]["status"]
        if status == RESOLVED_STATUS:
            suppressed_paths.append(path)
            continue
        line = "- [ ] " + protected_question(path, rows, markdown=True).removesuffix(".")
        if status in EXPLICIT_UNRESOLVED_STATUSES:
            line += f"; Status: `{STATUS_DISPLAY[status]}`"
        lines.append(line + ".")

    if not lines:
        lines.append("No unresolved protected-file authorization questions remain.")
    if suppressed_paths:
        lines.extend(
            [
                "",
                "Resolved protected-file questions suppressed from active prompts:",
            ]
        )
        lines.extend(f"- {decision_code_span(path)}" for path in sorted(suppressed_paths))
    return "\n".join(lines)


def format_filtered_maintainer_questionnaire(
    *,
    discovery: sync_candidates.RepositoryDiscovery,
    state: dict[str, Any],
) -> str:
    """Render preflight maintainer questions with resolved state keys suppressed."""
    resolved_keys = {
        decision["key"]
        for decision in decision_by_key(state).values()
        if decision["status"] == RESOLVED_STATUS
    }
    kept_lines: list[str] = []
    suppressed_keys: list[str] = []
    for line in sync_candidates.format_maintainer_questionnaire(discovery).splitlines():
        matching_key = next(
            (key for phrase, key in QUESTION_KEY_PHRASES if phrase.casefold() in line.casefold()),
            None,
        )
        if matching_key is not None and matching_key in resolved_keys:
            suppressed_keys.append(matching_key)
            continue
        kept_lines.append(line)

    lines: list[str] = []
    if kept_lines:
        lines.extend(kept_lines)
    else:
        lines.append("No unresolved maintainer questionnaire items remain.")
    if suppressed_keys:
        lines.extend(["", "Resolved maintainer questions suppressed from active prompts:"])
        lines.extend(f"- `{key}`" for key in sorted(set(suppressed_keys)))
    return "\n".join(lines)


def format_validation_plan(
    *,
    repo_root: Path,
    max_command_length: int,
) -> str:
    """Render the runnable validation plan from run_first_adoption_checks.py."""
    collection = first_adoption_checks.collect_present_regular_files(repo_root)
    plan = first_adoption_checks.build_check_plan(
        repo_root=repo_root,
        files=collection.files,
        max_command_length=max_command_length,
    )

    lines = [
        (
            "Source: `.template-sync/scripts/run_first_adoption_checks.py` "
            "`collect_present_regular_files` + `build_check_plan`."
        ),
        "",
        f"- Git-visible regular files: {len(collection.files)}",
    ]
    if collection.skipped_non_regular_paths:
        lines.append(
            "- Skipped non-regular Git-visible paths: "
            + ", ".join(f"`{path}`" for path in collection.skipped_non_regular_paths)
        )
    if plan.notes:
        lines.append("- Notes:")
        lines.extend(f"  - {note}" for note in plan.notes)
    lines.append(f"- Planned validation commands: {len(plan.commands)}")
    if not plan.commands:
        lines.append("  - No first-adoption checks are available to run.")
    else:
        for index, planned_command in enumerate(plan.commands, start=1):
            lines.append(
                "  - "
                f"{index}. [{planned_command.group_label}] "
                f"`{first_adoption_checks.format_command(planned_command.command)}`"
            )
    lines.extend(
        [
            "",
            "Run before the first adoption commit:",
            "",
            "```bash",
            "python .template-sync/scripts/run_first_adoption_checks.py --check",
            "```",
        ]
    )
    return "\n".join(lines)


def existing_durable_path_status(path: Path) -> str:
    """Describe a durable-state path, flagging symlinks the writer would refuse.

    ``Path.is_file()`` follows symlinks, so a symlinked target would read as
    ``found`` and a broken symlink as ``missing`` even though write mode rejects
    symlinks. Report symlinks distinctly so the summary matches write behavior.
    """
    if path.is_symlink():
        return "present as a symlink (write mode will refuse it)"
    return "found" if path.is_file() else "missing"


def format_existing_state_summary(
    *,
    todo_text: str | None,
    existing_state: ExistingBootstrapState,
    inputs: BootstrapInputs,
) -> str:
    """Render detected durable-state files and parser behavior."""
    todo_status = "found" if todo_text is not None else "missing"
    state_status = "found" if existing_state.state is not None else "missing"
    journal_status = existing_durable_path_status(inputs.journal_path)
    marker_status = existing_durable_path_status(inputs.marker_path)
    return "\n".join(
        [
            f"- `{repository_relative_path(inputs.todo_path, inputs.repo_root)}`: {todo_status}",
            f"- Bootstrap structured state block: {state_status}",
            (
                "- Loose Markdown checklist state: ignored for resumed-run suppression; "
                "only the structured state block or another documented structured source counts."
            ),
            f"- `{repository_relative_path(inputs.journal_path, inputs.repo_root)}`: {journal_status}",
            f"- `{repository_relative_path(inputs.marker_path, inputs.repo_root)}`: {marker_status}",
        ]
    )


def format_intended_operations(
    *,
    inputs: BootstrapInputs,
    write_result: BootstrapWriteResult,
) -> str:
    """Render write/print operations and preservation constraints."""
    return "\n".join(
        [
            "| Artifact | Intended operation | Result | Preservation rule |",
            "| --- | --- | --- | --- |",
            (
                f"| `{repository_relative_path(inputs.todo_path, inputs.repo_root)}` | "
                "Print proposed checklist; write creates it when absent or updates only the "
                "bootstrap state block with `--update-existing-todo-state`. | "
                f"{write_result.todo_status} | Preserve Markdown notes outside the delimited "
                "bootstrap state block. |"
            ),
            (
                f"| `{repository_relative_path(inputs.journal_path, inputs.repo_root)}` | "
                "Print journal scaffold; write creates it when absent. | "
                f"{write_result.journal_status} | Never overwrite existing journal content. |"
            ),
            (
                f"| `{repository_relative_path(inputs.marker_path, inputs.repo_root)}` | "
                "Print draft marker when template-sync support is retained or requested; "
                "write requires `--write-draft-marker`. | "
                f"{write_result.marker_status} | Never overwrite an existing marker. |"
            ),
        ]
    )


def format_protocol_constraints() -> str:
    """Render protocol-preservation constraints for the bootstrap report."""
    return "\n".join(
        [
            "- Do not edit protected instruction files without explicit path-scoped maintainer authorization in the current task.",
            "- Preserve retained agent platform protocol sections when protected entry points are later authorized for editing.",
            "- Do not treat `minimal-preservation` as protected-file authorization; it only limits an already authorized edit.",
            "- Do not finalize policy-dependent files while their structured state is `not_yet_asked` or `unavailable_manual_review_required`.",
            "- `asked_and_deferred` requires dependent-file status and follow-up evidence before dependent files can avoid misleading defaults.",
            "- Do not infer resolved owner decisions from Markdown checkboxes, prose wording, or copied preflight output.",
        ]
    )


def format_report(
    *,
    inputs: BootstrapInputs,
    todo_text: str,
    journal_text: str,
    marker_text: str | None,
    existing_todo_text: str | None,
    existing_state: ExistingBootstrapState,
    merged_state: dict[str, Any],
    write_result: BootstrapWriteResult,
    full_state: bool,
    max_command_length: int,
    output_encoding: str | None = None,
    validation_plan_text: str | None = None,
) -> str:
    """Render the full first-adoption bootstrap report."""
    human_display = partial(format_human_display, encoding=output_encoding)
    active_decisions, resolved_decisions, obsolete_decisions = partition_report_decisions(
        merged_state, inputs.ledger_rows
    )
    lines = [
        "# First-Adoption Bootstrap Report",
        "",
        (
            "Default mode is read-only. This report composes existing preflight, "
            "journal, raw-state, marker-validation, and first-adoption validation-plan "
            "helpers so owner decisions survive context transitions before pruning. "
            "The checklist uses JavaScript Object Notation (JSON) for its structured state."
        ),
        "",
        "## Existing Durable State",
        "",
        human_display(
            format_existing_state_summary(
                todo_text=existing_todo_text,
                existing_state=existing_state,
                inputs=inputs,
            )
        ),
        "",
        "## Intended Operations",
        "",
        human_display(format_intended_operations(inputs=inputs, write_result=write_result)),
        "",
        "## Protocol-Preservation Constraints",
        "",
        format_protocol_constraints(),
        "",
        "## Active Owner Questions And Blocked State",
        "",
        human_display(format_decision_list(active_decisions)),
        "",
        "## Resolved Structured Decisions",
        "",
        human_display(format_decision_list(resolved_decisions)),
        "",
        *(
            [
                "## Retained Obsolete Protected Decisions",
                "",
                ("These records have no matching current protected-decision key."),
                "",
                "1. Review the stored records.",
                "2. Remove the stored records that you no longer need.",
                "",
                human_display(format_decision_list(obsolete_decisions)),
                "",
            ]
            if obsolete_decisions
            else []
        ),
        "## Maintainer Questionnaire",
        "",
        human_display(
            format_filtered_maintainer_questionnaire(
                discovery=inputs.discovery,
                state=merged_state,
            )
        ),
        "",
        "## Protected-File Authorization Questions",
        "",
        human_display(
            format_filtered_protected_questions(
                ledger_rows=inputs.ledger_rows,
                state=merged_state,
            )
        ),
        "",
        "## Raw First-Adoption State",
        "",
        human_display(
            first_adoption_state.format_first_adoption_state(
                inputs.raw_state,
                full_state=full_state,
            )
        ),
        "",
        "## Runnable Validation Plan",
        "",
        (
            validation_plan_text
            if validation_plan_text is not None
            else format_validation_plan(
                repo_root=inputs.repo_root,
                max_command_length=max_command_length,
            )
        ),
        "",
        "## Proposed `_TODO-repo-init.md`",
        "",
        "```markdown",
        todo_text,
        "```",
        "",
        "## Proposed `_ADOPTION-DIFFICULTIES.md`",
        "",
        "```markdown",
        journal_text.rstrip(),
        "```",
    ]
    if marker_text is not None:
        lines.extend(
            [
                "",
                "## Draft `.template-sync/marker.yml`",
                "",
                (
                    "The draft marker is validated for YAML serialization, JSON Schema, "
                    "and protected-decision integrity before printing. Treat the included "
                    "module list as a pre-pruning draft and edit it after maintainer "
                    "module decisions are recorded."
                ),
                "",
                "```yaml",
                marker_text.rstrip(),
                "```",
            ]
        )
    lines.extend(
        [
            "",
            "## Reused Adoption Ledger",
            "",
            human_display(
                sync_candidates.append_deferred_candidate_section(
                    inputs.ledger_document,
                    inputs.marker_data.deferred_candidates,
                    encoding=output_encoding,
                )
            ),
        ]
    )
    return "\n".join(lines)


def output_round_trips(text: str, encoding: str | None) -> bool:
    """Check strict output representability without changing the selected codec."""
    if encoding is None:
        return True
    try:
        return text.encode(encoding).decode(encoding) == text
    except LookupError, UnicodeError:
        return False


def format_human_display(text: str, *, encoding: str | None) -> str:
    """Keep encodable reports unchanged and label an unambiguous diagnostic view."""
    if output_round_trips(text, encoding):
        return text
    escaped_lines = (
        sync_candidates.escape_deferred_field(line, ascii_only=True) for line in text.split("\n")
    )
    notice = (
        "Escaped display. Nonrepresentable text uses Python-style escapes. "
        "Literal backslashes are doubled. This section is diagnostic. "
        "Do not copy it as file content."
    )
    return notice + "\n\n" + "\n".join("    " + line for line in escaped_lines)


def require_output_encoding(text: str, *, label: str, encoding: str | None) -> None:
    """Refuse an inexact operative preview before any requested mutation."""
    if not output_round_trips(text, encoding):
        raise FirstAdoptionBootstrapError(
            f"The output encoding cannot represent {label} exactly. "
            "Select a lossless output configuration, such as 8-bit Unicode Transformation Format "
            "(UTF-8). No writes were attempted."
        )


def fail(message: str) -> NoReturn:
    """Print an error and exit non-zero."""
    print(f"ERROR: {message}", file=sys.stderr)
    raise SystemExit(1)


def main(argv: list[str] | None = None, *, stdout: TextIO = sys.stdout) -> int:
    """Run the first-adoption bootstrap command."""
    args = parse_args(sys.argv[1:] if argv is None else argv)
    cleanup_context = _ChecklistCleanupContext()
    try:
        if (
            args.github_api_base is not None
            and not args.include_github_metadata
            and not args.github_settings_evidence_stdin
        ):
            raise FirstAdoptionBootstrapError(
                "--github-api-base requires --include-github-metadata "
                "or --github-settings-evidence-stdin."
            )
        if args.update_existing_todo_state and not args.write:
            raise FirstAdoptionBootstrapError(
                "--update-existing-todo-state can only be used with --write."
            )
        if args.write_draft_marker and not args.write:
            raise FirstAdoptionBootstrapError("--write-draft-marker can only be used with --write.")

        repo_root = sync_candidates.resolve_repo_root(args.repo_root)
        marker_path = resolve_safe_repository_target_path(
            repo_root,
            args.marker,
            field_name="marker path",
        )
        manifest_path = resolve_safe_repository_target_path(
            repo_root,
            args.manifest,
            field_name="manifest path",
        )
        marker_schema_path = resolve_safe_repository_target_path(
            repo_root,
            args.marker_schema,
            field_name="marker schema path",
        )
        manifest_schema_path = resolve_safe_repository_target_path(
            repo_root,
            args.manifest_schema,
            field_name="manifest schema path",
        )
        todo_path = resolve_safe_repository_target_path(
            repo_root,
            args.todo_file,
            field_name="first-adoption checklist path",
        )
        journal_path = resolve_safe_repository_target_path(
            repo_root,
            args.journal_path,
            field_name="adoption journal path",
        )

        existing_todo_text, existing_state = read_existing_todo_state(todo_path)
        inputs = load_bootstrap_inputs(
            repo_root=repo_root,
            marker_path=marker_path,
            manifest_path=manifest_path,
            marker_schema_path=marker_schema_path,
            manifest_schema_path=manifest_schema_path,
            todo_path=todo_path,
            journal_path=journal_path,
            adoption_mode=args.adoption_mode,
            include_github_metadata=args.include_github_metadata,
            github_api_base=args.github_api_base,
            existing_todo_text=existing_todo_text,
            existing_state=existing_state,
        )
        default_state = default_bootstrap_state(
            ledger_rows=inputs.ledger_rows,
            marker_data=inputs.marker_data,
            marker_present=inputs.discovery.marker_present,
        )
        merged_state = merge_bootstrap_state(default_state, existing_state.state)
        todo_text = format_bootstrap_todo(
            inputs.discovery,
            inputs.marker_data,
            merged_state,
            github_settings_evidence=(
                sync_candidates.read_github_settings_evidence()
                if args.github_settings_evidence_stdin
                else None
            ),
        )

        journal_template_path = resolve_safe_repository_target_path(
            repo_root,
            initialize_adoption_journal.DEFAULT_JOURNAL_TEMPLATE_PATH,
            field_name="journal scaffold path",
        )
        try:
            journal_text = journal_template_path.read_text(encoding="utf-8")
        except OSError as error:
            raise FirstAdoptionBootstrapError(
                f"Unable to read journal scaffold: {os_error_summary(error)}"
            ) from error

        # The preview decision and the write decision are independent: a draft
        # marker may be needed for writing (--write --write-draft-marker) even when
        # the preview is suppressed (--draft-marker never). Compute the marker text
        # when either path needs it, but only surface the preview when printing.
        print_draft_marker = should_print_draft_marker(
            mode=args.draft_marker,
            marker_path=marker_path,
            marker_data=inputs.marker_data,
            manifest_path=manifest_path,
        )
        needs_marker_for_write = args.write and args.write_draft_marker
        marker_text: str | None = None
        if print_draft_marker or needs_marker_for_write:
            marker_document = draft_marker_document(
                source_repo=args.source_repo,
                manifest_modules=inputs.manifest_modules,
                existing_marker_data=inputs.marker_data,
            )
            validate_marker_document(
                marker_document,
                marker_path=marker_path,
                marker_schema_path=marker_schema_path,
                repo_root=repo_root,
            )
            marker_text = format_marker_yaml(marker_document)
        marker_preview_text = marker_text if print_draft_marker else None

        # Keep operative commands identical across preflight and final reporting.
        # The runnable check command collects the then-current files when executed.
        validation_plan_text = format_validation_plan(
            repo_root=repo_root,
            max_command_length=args.max_command_length,
        )
        source_review_text = (
            format_human_display(
                "\n".join(read_adopter_tasks(args.source_review_state_dir, repo_root)),
                encoding=stdout.encoding,
            )
            if args.source_review_state_dir is not None
            else ""
        )
        render_report = partial(
            format_report,
            inputs=inputs,
            todo_text=todo_text,
            journal_text=journal_text,
            marker_text=marker_preview_text,
            existing_todo_text=existing_todo_text,
            existing_state=existing_state,
            merged_state=merged_state,
            full_state=args.full_state,
            max_command_length=args.max_command_length,
            output_encoding=stdout.encoding,
            validation_plan_text=validation_plan_text,
        )
        operative_texts = {
            "the checklist preview": todo_text,
            "the journal preview": journal_text,
            "the validation commands": validation_plan_text,
        }
        if marker_preview_text is not None:
            operative_texts["the marker preview"] = marker_preview_text
        for label, text in operative_texts.items():
            require_output_encoding(text, label=label, encoding=stdout.encoding)
        preflight_report = render_report(
            write_result=BootstrapWriteResult("not attempted", "not attempted", "not attempted")
        )
        require_output_encoding(
            preflight_report + source_review_text,
            label="the complete report",
            encoding=stdout.encoding,
        )
        write_result = perform_writes(
            inputs=inputs,
            todo_text=todo_text,
            existing_todo_text=existing_todo_text,
            merged_state=merged_state,
            marker_text=marker_text,
            write=args.write,
            update_existing_todo_state=args.update_existing_todo_state,
            write_draft_marker=args.write_draft_marker,
            existing_state=existing_state,
            _cleanup_context=cleanup_context,
        )
        print(
            render_report(write_result=write_result),
            file=stdout,
        )
        if source_review_text:
            print(source_review_text, file=stdout)
    except (
        FirstAdoptionBootstrapError,
        first_adoption_state.BootstrapStateError,
        TemplateSyncMaterializationError,
        sync_candidates.CandidateGenerationError,
        first_adoption_checks.FirstAdoptionCheckError,
        initialize_adoption_journal.AdoptionJournalError,
    ) as error:
        fail(_format_checklist_failure(error, cleanup_context))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
