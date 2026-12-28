"""Inspect first-adoption repository state and read the checklist decision record."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from calendar import monthrange
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

_SHARED_SCRIPTS = Path(__file__).resolve().parents[2] / ".github" / "scripts"
if str(_SHARED_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SHARED_SCRIPTS))

from instruction_contract_core import (  # noqa: E402 - Use the co-retained shared engine.
    _BoundedProcessCaptureError,
    _run_bounded_process,
)
from template_sync_materialization_helpers import (  # noqa: E402
    DEFAULT_MARKER_PATH,
    repository_relative_path,
)

DEFAULT_ADOPTION_TODO_PATH = "_TODO-repo-init.md"
DEFAULT_ADOPTION_JOURNAL_PATH = "_ADOPTION-DIFFICULTIES.md"
DEFAULT_STATE_SAMPLE_LIMIT = 8
BOOTSTRAP_STATE_SCHEMA_VERSION = 1
BOOTSTRAP_STATE_BEGIN = "<!-- first-adoption-bootstrap-state: begin v1"
BOOTSTRAP_STATE_END = "first-adoption-bootstrap-state: end -->"
_BOOTSTRAP_STATE_BEGIN_LINE = re.compile(
    rf"^[ \t]*{re.escape(BOOTSTRAP_STATE_BEGIN)}[^\n]*", re.MULTILINE
)
_JSON_WHITESPACE = re.compile(r"[ \t\r\n]*")
PRIVACY_KEY = "privacy.private_context_quarantine"
PRIVACY_CATEGORY = "privacy_review"
PRIVACY_QUESTION = "Has the maintainer reviewed the intended public artifacts for private context?"
PRIVACY_GUIDE_URL = (
    "https://github.com/franklesniak/copilot-repo-template/blob/HEAD/"
    "GETTING_STARTED_EXISTING_REPO.md#review-intended-public-artifacts-for-private-context"
)
PRIVACY_STATUS_TEXT = {
    "not_yet_asked": "The maintainer review has not been requested. Keep affected work unfinalized.",
    "asked_and_deferred": "The maintainer deferred review. Keep affected work unfinalized.",
    "unavailable_manual_review_required": (
        "The maintainer must complete a manual review. Keep affected work unfinalized."
    ),
    "resolved": (
        "A saved resolution is historical. Confirm that the review covers the current intended "
        "public artifacts and verify maintainer attribution before finalizing."
    ),
}
_UTC_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt][0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?(?:[Zz]|[+-]00:00)"
)
# UTC insertions published in https://data.iana.org/time-zones/tzdb/leapseconds.
_UTC_LEAP_DATES = frozenset(
    [
        "1972-06-30",
        "1972-12-31",
        "1973-12-31",
        "1974-12-31",
        "1975-12-31",
        "1976-12-31",
        "1977-12-31",
        "1978-12-31",
        "1979-12-31",
        "1981-06-30",
        "1982-06-30",
        "1983-06-30",
        "1985-06-30",
        "1987-12-31",
        "1989-12-31",
        "1990-12-31",
        "1992-06-30",
        "1993-06-30",
        "1994-06-30",
        "1995-12-31",
        "1997-06-30",
        "1998-12-31",
        "2005-12-31",
        "2008-12-31",
        "2012-06-30",
        "2015-06-30",
        "2016-12-31",
    ]
)
UNAVAILABLE_STATE_MARKER = " unavailable: "
SPECIAL_STATE_PATHS = (
    ".template-sync/",
    DEFAULT_MARKER_PATH,
    ".github/",
    "AGENTS.md",
    "CLAUDE.md",
    "GEMINI.md",
    ".hermes.md",
    ".cursor/",
    ".claude/",
    ".codex/",
    ".vscode/",
    "node_modules/",
)
EMPTY_TREE_SKIP_DIRS = frozenset(
    {
        ".git",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".terraform",
        ".venv",
        "__pycache__",
        "build",
        "dist",
        "node_modules",
        "venv",
    }
)


GitRunner = Callable[[Path, list[str]], subprocess.CompletedProcess[str]]


class BootstrapStateError(RuntimeError):
    """Raised when an owned checklist state block cannot be read."""


class GitStateCaptureError(BootstrapStateError):
    """Reject incomplete process evidence without inventing an exit status."""


class _UnavailableGitState(str):
    """Identify an owned unavailable result without reserving any path spelling."""


class PrivacyCheckpointError(BootstrapStateError):
    """Reject a privacy record without reporting user-supplied field names or values."""

    def __init__(self) -> None:
        """Use the same safe diagnostic for every rejected privacy record."""
        super().__init__("Invalid first-adoption privacy checkpoint.")


@dataclass(frozen=True)
class ExistingBootstrapState:
    """Parsed checklist state and the offsets of its owned block."""

    state: dict[str, Any] | None
    start: int | None
    end: int | None


def default_privacy_checkpoint() -> dict[str, object]:
    """Return the unanswered record for a first run or a checklist without this item."""
    return {
        "key": PRIVACY_KEY,
        "category": PRIVACY_CATEGORY,
        "question": PRIVACY_QUESTION,
        "status": "not_yet_asked",
        "dependent_files": [],
        "notes": "",
        "answer": "",
        "evidence": "",
        "owner": "",
        "updated_utc": "",
        "dependent_file_status": "not_finalized",
    }


def _is_privacy_identity(field: str, value: object) -> bool:
    return (
        (field == "key" and value == PRIVACY_KEY)
        or (field == "category" and value == PRIVACY_CATEGORY)
        or (field == "question" and value == PRIVACY_QUESTION)
    )


class _DecodedStateObject(dict[str, object]):
    """Keep duplicate-field evidence until the privacy record is validated."""

    def __init__(self, pairs: list[tuple[str, object]]) -> None:
        super().__init__(pairs)
        self.has_duplicates = len(self) != len(pairs)
        self.is_privacy_record = any(_is_privacy_identity(key, value) for key, value in pairs)
        decision_lists = [value for key, value in pairs if key == "decisions"]
        self.has_duplicate_privacy_lists = len(decision_lists) > 1 and any(
            _contains_privacy_record(items) for items in decision_lists
        )


def _is_privacy_record(record: object) -> bool:
    if isinstance(record, _DecodedStateObject):
        return record.is_privacy_record
    return isinstance(record, dict) and (
        record.get("key") == PRIVACY_KEY
        or record.get("category") == PRIVACY_CATEGORY
        or record.get("question") == PRIVACY_QUESTION
    )


def _contains_privacy_record(records: object) -> bool:
    return _is_privacy_record(records) or (
        isinstance(records, list) and any(_is_privacy_record(record) for record in records)
    )


def _is_utc_timestamp(value: object) -> bool:
    if not isinstance(value, str) or not _UTC_TIMESTAMP.fullmatch(value):
        return False
    year, month, day = map(int, value[:10].split("-"))
    hour, minute, second = map(int, value[11:19].split(":"))
    if not 1 <= month <= 12 or not 1 <= day <= monthrange(year, month)[1]:
        return False
    if hour >= 24 or minute >= 60:
        return False
    if second == 60:
        return (hour, minute) == (23, 59) and value[:10] in _UTC_LEAP_DATES
    return second < 60


def recorded_privacy_checkpoint(
    state: dict[str, Any] | None,
) -> dict[str, object] | None:
    """Return a validated stored decision, or None when no privacy decision is recorded."""
    if isinstance(state, _DecodedStateObject) and state.has_duplicate_privacy_lists:
        raise PrivacyCheckpointError()
    raw_records = [] if state is None else state.get("decisions", [])
    if not isinstance(raw_records, list):
        if _is_privacy_record(raw_records):
            raise PrivacyCheckpointError()
        return None
    matches = [record for record in raw_records if _is_privacy_record(record)]
    if not matches:
        return None
    if len(matches) != 1:
        raise PrivacyCheckpointError()
    record = cast(dict[str, object], matches[0])
    if isinstance(record, _DecodedStateObject) and record.has_duplicates:
        raise PrivacyCheckpointError()
    if record.keys() != default_privacy_checkpoint().keys():
        raise PrivacyCheckpointError()

    status = record["status"]
    resolved = status == "resolved"
    updated_utc = record["updated_utc"]
    if (
        record["key"] != PRIVACY_KEY
        or record["category"] != PRIVACY_CATEGORY
        or record["question"] != PRIVACY_QUESTION
        or not isinstance(status, str)
        or status not in PRIVACY_STATUS_TEXT
        or record["dependent_files"] != []
        or record["notes"] != ""
        or record["answer"] != ("reviewed" if resolved else "")
        or record["evidence"] not in ("", "manual_content_review")
        or record["owner"] not in ("", "maintainer")
        or (updated_utc != "" and not _is_utc_timestamp(updated_utc))
        or record["dependent_file_status"] != ("reviewed" if resolved else "not_finalized")
    ):
        raise PrivacyCheckpointError()
    return dict(record)


def privacy_checkpoint(state: dict[str, Any] | None) -> dict[str, object]:
    """Return the recorded privacy decision or the default for the generating views."""
    return recorded_privacy_checkpoint(state) or default_privacy_checkpoint()


def _validate_state_nesting(value: object) -> None:
    """Apply the runtime nesting budget even when the decoder accepts a deeper value."""
    limit = sys.getrecursionlimit()
    pending = [(value, 1)]
    while pending:
        item, depth = pending.pop()
        children: Iterable[object]
        if isinstance(item, dict):
            children = cast(dict[str, object], item).values()
        elif isinstance(item, list):
            children = cast(list[object], item)
        else:
            continue
        if depth > limit:
            raise BootstrapStateError(
                f"Bootstrap state block is not valid JSON: nesting exceeds {limit} levels."
            )
        pending.extend((child, depth + 1) for child in children if isinstance(child, (dict, list)))


def _decode_state_block(
    text: str, begin: re.Match[str]
) -> tuple[ExistingBootstrapState, tuple[str, str | None] | None]:
    """Read one framed JSON object and retain an ordinary duplicate from the decoder."""
    if begin.end() == len(text):
        raise BootstrapStateError("Bootstrap state block begin marker is incomplete.")
    leading_space = _JSON_WHITESPACE.match(text, begin.end() + 1)
    assert leading_space is not None
    json_start = leading_space.end()
    if json_start == len(text) or text.startswith(BOOTSTRAP_STATE_END, json_start):
        raise BootstrapStateError("Bootstrap state block begin marker is incomplete.")

    duplicate: tuple[str, str | None] | None = None

    def decode_object(pairs: list[tuple[str, object]]) -> _DecodedStateObject:
        nonlocal duplicate
        item = _DecodedStateObject(pairs)
        if duplicate is None and item.has_duplicates:
            seen: set[str] = set()
            for name, _ in pairs:
                if name in seen:
                    key = next(
                        (
                            value
                            for field, value in pairs
                            if field == "key" and isinstance(value, str)
                        ),
                        None,
                    )
                    duplicate = (name, key)
                    break
                seen.add(name)
        return item

    try:
        parsed, json_end = json.JSONDecoder(object_pairs_hook=decode_object).raw_decode(
            text, json_start
        )
    except json.JSONDecodeError as error:
        raise BootstrapStateError(f"Bootstrap state block is not valid JSON: {error}") from error
    except (ValueError, RecursionError) as error:
        raise BootstrapStateError(
            "Bootstrap state block is not valid JSON: JSON could not be decoded."
        ) from error

    trailing_space = _JSON_WHITESPACE.match(text, json_end)
    assert trailing_space is not None
    end = trailing_space.end()
    if not text.startswith(BOOTSTRAP_STATE_END, end):
        next_begin = _BOOTSTRAP_STATE_BEGIN_LINE.search(text, end)
        block_limit = next_begin.start() if next_begin is not None else len(text)
        if text.find(BOOTSTRAP_STATE_END, end, block_limit) != -1:
            raise BootstrapStateError(
                "Bootstrap state block has intervening text between its JSON and end marker."
            )
        raise BootstrapStateError("Bootstrap state block end marker is missing.")

    if not isinstance(parsed, dict):
        raise BootstrapStateError("Bootstrap state block must contain a JSON object.")
    return (
        ExistingBootstrapState(
            state=cast(dict[str, Any], parsed),
            start=begin.start(),
            end=end + len(BOOTSTRAP_STATE_END),
        ),
        duplicate,
    )


def _reject_later_privacy_blocks(text: str, start: int) -> None:
    """Reject a later owned privacy decision and leave unrelated blocks alone."""
    for begin in _BOOTSTRAP_STATE_BEGIN_LINE.finditer(text, start):
        try:
            parsed, _ = _decode_state_block(text, begin)
        except BootstrapStateError:
            # An unrelated malformed block does not replace the authoritative state.
            continue
        state = parsed.state
        if isinstance(state, _DecodedStateObject) and (
            state.has_duplicate_privacy_lists or _contains_privacy_record(state.get("decisions"))
        ):
            raise PrivacyCheckpointError()


def find_bootstrap_state(text: str) -> ExistingBootstrapState:
    """Read the authoritative block and validate privacy before ordinary diagnostics."""
    # Treat lone CR as a line boundary without changing the original text offsets.
    text = re.sub(r"\r(?!\n)", "\n", text)
    begin = _BOOTSTRAP_STATE_BEGIN_LINE.search(text)
    if begin is None:
        return ExistingBootstrapState(state=None, start=None, end=None)

    parsed, duplicate = _decode_state_block(text, begin)
    assert parsed.state is not None and parsed.end is not None
    recorded_privacy_checkpoint(parsed.state)
    _reject_later_privacy_blocks(text, parsed.end)
    if duplicate is not None:
        name, key = duplicate
        context = f" in object with key {key!r}" if key is not None else ""
        raise BootstrapStateError(
            f"Bootstrap state block has duplicate JSON object name {name!r}{context}."
        )

    _validate_state_nesting(parsed.state)
    version = parsed.state.get("schema_version")
    if type(version) is not int or version != BOOTSTRAP_STATE_SCHEMA_VERSION:
        raise BootstrapStateError("Unsupported bootstrap state schema_version.")
    return parsed


def format_privacy_checkpoint(state: dict[str, Any] | None) -> str:
    """Render only the approved status and fixed guidance, with no arbitrary input."""
    record = recorded_privacy_checkpoint(state)
    if record is None:
        status_line = (
            "- Status: unrecorded in structured state. Confirm the maintainer's current decision. "
            "If starting a new checkpoint, use `not_yet_asked`. "
            "Keep affected work unfinalized while review is unresolved."
        )
    else:
        status = cast(str, record["status"])
        status_line = f"- Status: `{status}`. {PRIVACY_STATUS_TEXT[status]}"
    return "\n".join(
        [
            "## First-Adoption Privacy Review",
            "",
            f"- `{PRIVACY_KEY}` - {PRIVACY_QUESTION}",
            status_line,
            f"- Follow the [first-adoption privacy review procedure]({PRIVACY_GUIDE_URL}).",
            "- Review pre-existing state and free text before sharing this output.",
        ]
    )


@dataclass(frozen=True)
class SpecialPathState:
    """Presence and ignore-state details for a path that matters during adoption."""

    path: str
    exists: bool
    kind: str
    ignored: bool | None

    @property
    def summary(self) -> str:
        """Return a deterministic Markdown-safe summary line."""
        presence = "present" if self.exists else "absent"
        if self.ignored is None:
            ignored = "unknown"
        else:
            ignored = "yes" if self.ignored else "no"
        return f"`{self.path}`: {presence} {self.kind}; ignored: {ignored}"


@dataclass(frozen=True)
class FirstAdoptionState:
    """Raw read-only state used by first-adoption preflight reporting."""

    marker_evidence: tuple[str, ...]
    adoption_notes: tuple[str, ...]
    tracked_files: tuple[str, ...]
    untracked_files: tuple[str, ...]
    ignored_files: tuple[str, ...]
    empty_directory_trees: tuple[str, ...]
    missing_state_files: tuple[str, ...]
    special_paths: tuple[SpecialPathState, ...]


def run_git(repo_root: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    """Bound binary capture while preserving the caller's effective Git policy.

    Path queries use NUL framing, validated as bytes before strict UTF-8
    decoding. Text diagnostics use backslash replacement only for display;
    replacement text is never accepted as a repository path identity.
    """
    command = ["git", "-C", str(repo_root), *args]
    try:
        result = _run_bounded_process(
            command,
            environment=dict(os.environ),
            timeout=30,
            output_limit=1024 * 1024,
            stdin=subprocess.DEVNULL,
        )
    except OSError as error:
        raise GitStateCaptureError("Git could not start.") from error
    except _BoundedProcessCaptureError as error:
        raise GitStateCaptureError(
            "Git output could not be captured completely within the process limits."
        ) from error
    if args[:1] == ["ls-files"] and result.returncode == 0:
        if "-z" not in args:
            raise GitStateCaptureError("Git path output requires NUL-delimited records.")
        output = result.stdout
        if output and (
            not output.endswith(b"\0") or any(not part for part in output[:-1].split(b"\0"))
        ):
            raise GitStateCaptureError("Git path output has malformed NUL-delimited records.")
        try:
            stdout = output.decode("utf-8", errors="strict")
        except UnicodeDecodeError as error:
            raise GitStateCaptureError("Git path output is not valid UTF-8.") from error
    else:
        stdout = result.stdout.decode("utf-8", errors="backslashreplace")
    return subprocess.CompletedProcess(
        result.args,
        result.returncode,
        stdout,
        result.stderr.decode("utf-8", errors="backslashreplace"),
    )


def command_detail(result: subprocess.CompletedProcess[str]) -> str:
    """Return a compact diagnostic from a command result."""
    for stream_text in (result.stderr, result.stdout):
        for line in stream_text.splitlines():
            if line.strip():
                return line.strip()[:500]
    return f"exit {result.returncode}"


def git_lines(
    repo_root: Path,
    args: list[str],
    label: str,
    *,
    git_runner: GitRunner,
) -> tuple[str, ...]:
    """Return exact NUL-delimited path identities or an owned unavailable entry."""
    try:
        result = git_runner(repo_root, [*args, "-z"])
    except GitStateCaptureError as error:
        return (_UnavailableGitState(f"{label}{UNAVAILABLE_STATE_MARKER}{error}"),)
    if result.returncode != 0:
        return (_UnavailableGitState(f"{label}{UNAVAILABLE_STATE_MARKER}{command_detail(result)}"),)
    output = result.stdout
    if not output:
        return ()
    if not output.endswith("\0") or any(not part for part in output[:-1].split("\0")):
        return (_UnavailableGitState(f"{label}{UNAVAILABLE_STATE_MARKER}malformed path records"),)
    return tuple(sorted(set(output[:-1].split("\0"))))


def path_kind(repo_root: Path, relative_path: str) -> tuple[bool, str]:
    """Return presence and path kind for a repository-relative path."""
    path = repo_root / relative_path.rstrip("/")
    if path.is_symlink():
        return True, "symlink"
    if path.is_dir():
        return True, "directory"
    if path.is_file():
        return True, "file"
    if path.exists():
        return True, "path"
    return False, "path"


def is_ignored_path(repo_root: Path, relative_path: str, *, git_runner: GitRunner) -> bool | None:
    """Return whether Git treats a path as ignored, or ``None`` when unknown.

    ``git check-ignore -q`` exits 0 when the path is ignored and 1 when it is
    not. A higher exit code (for example 128 outside a Git repository, or when
    Git is otherwise unavailable) means the ignore status cannot be determined;
    that case returns ``None`` so the inventory reports ``ignored: unknown``
    instead of misreporting ``ignored: no``.
    """
    try:
        result = git_runner(
            repo_root,
            ["check-ignore", "-q", "--", relative_path.rstrip("/")],
        )
    except GitStateCaptureError:
        return None
    if result.returncode == 0:
        return True
    if result.returncode == 1:
        return False
    return None


def collect_special_paths(
    repo_root: Path, *, git_runner: GitRunner
) -> tuple[SpecialPathState, ...]:
    """Return presence and ignore details for first-adoption high-signal paths."""
    states: list[SpecialPathState] = []
    for relative_path in SPECIAL_STATE_PATHS:
        exists, kind = path_kind(repo_root, relative_path)
        states.append(
            SpecialPathState(
                path=relative_path,
                exists=exists,
                kind=kind,
                ignored=is_ignored_path(repo_root, relative_path, git_runner=git_runner),
            )
        )
    return tuple(states)


def collect_empty_directory_trees(repo_root: Path) -> tuple[str, ...]:
    """Return physical empty directory-tree roots without following symlinks."""
    root = repo_root.resolve()
    empty_directories: set[Path] = set()

    def is_empty_tree(directory: Path) -> bool:
        try:
            children = sorted(directory.iterdir(), key=lambda child: child.name)
        except OSError:
            return False

        has_entry = False
        all_children_empty = True
        for child in children:
            if child.name in EMPTY_TREE_SKIP_DIRS and child.is_dir():
                has_entry = True
                all_children_empty = False
                continue
            if child.is_symlink():
                has_entry = True
                all_children_empty = False
                continue
            if child.is_dir():
                try:
                    child.resolve().relative_to(root)
                except OSError, ValueError:
                    has_entry = True
                    all_children_empty = False
                    continue
                has_entry = True
                if not is_empty_tree(child):
                    all_children_empty = False
                continue
            has_entry = True
            all_children_empty = False

        is_empty = not has_entry or all_children_empty
        if directory != root and is_empty:
            empty_directories.add(directory)
        return is_empty

    is_empty_tree(root)

    empty_roots: list[Path] = []
    for directory in sorted(empty_directories):
        if any(parent in empty_directories for parent in directory.parents if parent != root):
            continue
        empty_roots.append(directory)

    return tuple(
        f"{repository_relative_path(directory, root)}/" for directory in sorted(empty_roots)
    )


def is_regular_file(path: Path) -> bool:
    """Return whether ``path`` is a regular file rather than a symlink or directory.

    Adoption note and state files are expected to be plain regular files. Using
    this stricter check instead of ``Path.exists()`` avoids misreporting a
    directory or symlink as a present state file.
    """
    return path.is_file() and not path.is_symlink()


def existing_note_entries(todo_path: Path, journal_path: Path, repo_root: Path) -> tuple[str, ...]:
    """Return found adoption note entries in lexicographic order."""
    entries: list[str] = []
    for path in (todo_path, journal_path):
        if is_regular_file(path):
            entries.append(f"`{repository_relative_path(path, repo_root)}` found")
    return tuple(sorted(entries))


def missing_state_entries(
    marker_path: Path,
    todo_path: Path,
    journal_path: Path,
    repo_root: Path,
) -> tuple[str, ...]:
    """Return missing adoption state files in lexicographic order."""
    entries: list[str] = []
    for path in (marker_path, todo_path, journal_path):
        if not is_regular_file(path):
            entries.append(repository_relative_path(path, repo_root))
    return tuple(sorted(entries))


def marker_evidence_entries(marker_path: Path, repo_root: Path) -> tuple[str, ...]:
    """Return marker directory and marker-file evidence as separate facts."""
    template_sync_dir = repo_root / ".template-sync"
    directory_status = "present" if template_sync_dir.is_dir() else "not found"
    marker_status = "found" if is_regular_file(marker_path) else "missing"
    return (
        f"`.template-sync/` directory {directory_status}",
        f"`{repository_relative_path(marker_path, repo_root)}` {marker_status}",
    )


def inspect_first_adoption_state(
    *,
    repo_root: Path,
    marker_path: Path,
    todo_path: Path,
    journal_path: Path,
    git_runner: GitRunner = run_git,
) -> FirstAdoptionState:
    """Return raw first-adoption Git and filesystem state without mutations."""
    return FirstAdoptionState(
        marker_evidence=marker_evidence_entries(marker_path, repo_root),
        adoption_notes=existing_note_entries(todo_path, journal_path, repo_root),
        tracked_files=git_lines(
            repo_root,
            ["ls-files", "--cached"],
            "tracked files",
            git_runner=git_runner,
        ),
        untracked_files=git_lines(
            repo_root,
            ["ls-files", "--others", "--exclude-standard"],
            "untracked files",
            git_runner=git_runner,
        ),
        ignored_files=git_lines(
            repo_root,
            ["ls-files", "--others", "--ignored", "--exclude-standard", "--directory"],
            "ignored files",
            git_runner=git_runner,
        ),
        empty_directory_trees=collect_empty_directory_trees(repo_root),
        missing_state_files=missing_state_entries(marker_path, todo_path, journal_path, repo_root),
        special_paths=collect_special_paths(repo_root, git_runner=git_runner),
    )


def format_state_items(
    *,
    title: str,
    items: tuple[str, ...],
    empty_text: str,
    full_state: bool,
    sample_limit: int,
) -> str:
    """Render one bounded or full raw-state category."""
    count = "unavailable" if any(is_unavailable_entry(item) for item in items) else str(len(items))
    lines = [f"### {title}", "", f"- Count: {count}"]
    if not items:
        lines.append(f"- {empty_text}")
        return "\n".join(lines)

    visible_items = items if full_state else items[:sample_limit]
    label = "Entries" if full_state or len(items) <= sample_limit else "Sample"
    lines.append(f"- {label}:")
    for item in visible_items:
        lines.append(f"  - {item}")
    if not full_state and len(items) > sample_limit:
        lines.append(
            f"  - Remainder: {len(items) - sample_limit} entr"
            f"{'y' if len(items) - sample_limit == 1 else 'ies'} not shown; "
            "rerun with `--full-state` to list every entry."
        )
    return "\n".join(lines)


def is_unavailable_entry(entry: str) -> bool:
    """Return whether ``entry`` is a ``git_lines`` unavailable status, not a path."""
    return isinstance(entry, _UnavailableGitState)


def format_path_items(paths: tuple[str, ...]) -> tuple[str, ...]:
    """Return repository paths as Markdown code spans, leaving status lines plain.

    Entries produced by :func:`git_lines` when a Git command fails are
    human-readable ``<label> unavailable: <detail>`` status strings rather than
    repository paths, so they are returned without code-span formatting.
    """
    entries: list[str] = []
    for entry in paths:
        if is_unavailable_entry(entry):
            entries.append(entry)
        elif not entry.isprintable() or entry != entry.strip() or "`" in entry:
            literal = json.dumps(entry, ensure_ascii=True).replace("`", "\\u0060")
            entries.append(f"`{literal}` (JSON string)")
        else:
            entries.append(f"`{entry}`")
    return tuple(entries)


def format_first_adoption_state(
    state: FirstAdoptionState,
    *,
    full_state: bool = False,
    sample_limit: int = DEFAULT_STATE_SAMPLE_LIMIT,
) -> str:
    """Render raw first-adoption state with bounded default output."""
    if sample_limit < 1:
        raise ValueError("sample_limit must be at least 1")

    categories = (
        (
            "Marker Evidence",
            state.marker_evidence,
            "No marker evidence was available.",
        ),
        (
            "Adoption Notes",
            state.adoption_notes,
            "No adoption note files were found.",
        ),
        (
            "Tracked Files",
            format_path_items(state.tracked_files),
            "No tracked files were reported by Git.",
        ),
        (
            "Untracked Files",
            format_path_items(state.untracked_files),
            "No untracked non-ignored files were reported by Git.",
        ),
        (
            "Ignored Files And Directories",
            format_path_items(state.ignored_files),
            "No ignored files or directories were reported by Git.",
        ),
        (
            "Physical Empty Directory Trees",
            format_path_items(state.empty_directory_trees),
            "No physically empty directory trees were found.",
        ),
        (
            "Missing State Files",
            format_path_items(state.missing_state_files),
            "No expected first-adoption state files are missing.",
        ),
        (
            "High-Signal Path Inventory",
            tuple(path_state.summary for path_state in state.special_paths),
            "No high-signal paths were configured for inspection.",
        ),
    )

    lines = [
        (
            "The categories below are read-only Git and filesystem evidence. "
            "Tracked, untracked, and ignored entries are Git state; empty "
            "directory trees are physical filesystem state that Git does not track."
        ),
        "",
        (
            "Default output is bounded and deterministic. Use `--full-state` with "
            "`--preflight` to list every entry."
        ),
    ]
    for title, items, empty_text in categories:
        lines.extend(
            (
                "",
                format_state_items(
                    title=title,
                    items=items,
                    empty_text=empty_text,
                    full_state=full_state,
                    sample_limit=sample_limit,
                ),
            )
        )
    return "\n".join(lines)
