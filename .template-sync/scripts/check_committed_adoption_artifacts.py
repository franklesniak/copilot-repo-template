"""Check first-adoption deliverable expectations against one reviewed commit."""

from __future__ import annotations

import argparse
import json
import ntpath
import re
import stat
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO, cast

if __name__ == "__main__":
    # The deployed checker must leave the worktree untouched even on its first run.
    sys.dont_write_bytecode = True

from materialize_downstream_adoption import (
    GitVersion,
    MaterializationError,
    detect_git_version,
    partial_promisor_guard_reason,
    run_source_git,
    source_fsmonitor_safety,
)
from template_sync_materialization_helpers import (
    RepositoryPathError,
    normalize_repository_path,
)

GIT_METADATA_NAME = re.compile(r"(?:\.git|git~[0-9]+)", re.IGNORECASE)
COMMIT_ID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", re.IGNORECASE)
EXPECTATION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
KINDS = frozenset({"required", "claimed", "optional", "absent"})
TREE_MODES = {
    b"100644": "file",
    b"100755": "file",
    b"040000": "directory",
    b"120000": "symlink",
    b"160000": "gitlink",
}


class ArtifactCheckError(ValueError):
    """Raised when the expectation inventory or Git evidence cannot be checked."""


@dataclass(frozen=True)
class Disposition:
    """An owner-attributed deferral or withdrawal recorded by the operator."""

    action: str
    owner: str
    evidence: str


@dataclass(frozen=True)
class Expectation:
    """One source's independent expectation for a repository-relative path."""

    identity: str
    source: str
    kind: str
    path: str
    entry: str
    disposition: Disposition | None


def text_field(row: dict[str, object], field: str) -> str:
    """Require a nonempty, unpadded text field."""
    value = row.get(field)
    if not isinstance(value, str) or not value or value.strip() != value:
        raise ArtifactCheckError(f"{field} requires nonempty text without surrounding whitespace.")
    return value


def exact_path(value: str) -> str:
    """Validate a literal, portable path without interpreting it as a pattern."""
    try:
        path, directory_prefix = normalize_repository_path(value, "path")
    except RepositoryPathError as error:
        raise ArtifactCheckError("Use an exact repository-relative POSIX path.") from error
    if directory_prefix or any(
        GIT_METADATA_NAME.fullmatch(part) or ":" in part or ntpath.isreserved(part)
        for part in path.split("/")
    ):
        raise ArtifactCheckError(
            "Use a portable Git path with no trailing slash or metadata component."
        )
    return path


def unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Reject ambiguous JSON fields before interpreting an expectation."""
    result: dict[str, object] = {}
    for name, value in pairs:
        if name in result:
            raise ArtifactCheckError("Expectation inventory contains a duplicate JSON field.")
        result[name] = value
    return result


def parse_disposition(row: dict[str, object], kind: str) -> Disposition | None:
    """Keep authority evidence attached to a single eligible discretionary row."""
    if "disposition" not in row:
        return None
    raw = row["disposition"]
    if not isinstance(raw, dict) or set(raw) != {"action", "owner", "evidence"}:
        raise ArtifactCheckError("A disposition requires action, owner, and evidence fields.")
    fields = cast(dict[str, object], raw)
    action = text_field(fields, "action")
    if not (
        (action == "deferred" and kind in {"claimed", "optional"})
        or (action == "withdrawn" and kind == "claimed")
    ):
        raise ArtifactCheckError("Only discretionary expectations support that disposition.")
    return Disposition(action, text_field(fields, "owner"), text_field(fields, "evidence"))


def parse_expectations(raw: str) -> list[Expectation]:
    """Parse an explicit inventory without treating edited prose as a withdrawal."""
    try:
        document = json.loads(raw, object_pairs_hook=unique_object)
    except json.JSONDecodeError as error:
        raise ArtifactCheckError(
            f"Invalid expectation JSON at line {error.lineno}, column {error.colno}."
        ) from error
    except RecursionError as error:
        raise ArtifactCheckError("Expectation inventory is nested too deeply.") from error
    if not isinstance(document, list) or not document:
        raise ArtifactCheckError("Supply a nonempty JSON list of adoption artifact expectations.")

    expectations: list[Expectation] = []
    identities: set[str] = set()
    for position, value in enumerate(cast(list[object], document), start=1):
        if not isinstance(value, dict):
            raise ArtifactCheckError(f"Expectation {position} must be a JSON object.")
        row = cast(dict[str, object], value)
        if row.keys() - {"id", "source", "kind", "path", "entry", "disposition"}:
            raise ArtifactCheckError(f"Expectation {position} includes an unknown field.")
        identity = text_field(row, "id")
        if not EXPECTATION_ID.fullmatch(identity) or identity in identities:
            raise ArtifactCheckError(f"Expectation {position} requires a unique, simple ID.")
        kind = text_field(row, "kind")
        if kind not in KINDS:
            raise ArtifactCheckError(f"Expectation {position} has an unknown kind.")
        entry = text_field(row, "entry") if "entry" in row else "file"
        if entry not in {"file", "directory"}:
            raise ArtifactCheckError(f"Expectation {position} has an incompatible entry option.")
        expectations.append(
            Expectation(
                identity=identity,
                source=text_field(row, "source"),
                kind=kind,
                path=exact_path(text_field(row, "path")),
                entry=entry,
                disposition=parse_disposition(row, kind),
            )
        )
        identities.add(identity)
    return expectations


def local_kind(repo: Path, path: str) -> str:
    """Inspect entry metadata without following link or reparse-point components."""
    current = repo
    parts = path.split("/")
    for index, part in enumerate(parts):
        current = current / part
        try:
            entry = current.lstat()
        except FileNotFoundError, NotADirectoryError:
            return "missing"
        if stat.S_ISLNK(entry.st_mode) or (
            getattr(entry, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            return "link or reparse point"
        if index < len(parts) - 1 and not stat.S_ISDIR(entry.st_mode):
            return "missing"
    if stat.S_ISDIR(entry.st_mode):
        return "directory"
    return "file" if stat.S_ISREG(entry.st_mode) else "incompatible entry"


def git(repo: Path, *args: str) -> bytes:
    """Read Git evidence without replacement objects, lazy fetches, or optional locks."""
    result = run_source_git(repo, ["--no-replace-objects", *args], text=False)
    if result.returncode != 0:
        raise ArtifactCheckError(f"Git evidence command failed with exit code {result.returncode}.")
    return cast(bytes, result.stdout)


def pinned_commit(repo: Path, value: str) -> str:
    """Accept only the full object ID of an available commit."""
    identity = value.lower()
    if COMMIT_ID.fullmatch(identity):
        result = run_source_git(
            repo,
            [
                "--no-replace-objects",
                "rev-parse",
                "--verify",
                "--end-of-options",
                f"{identity}^{{commit}}",
            ],
        )
        if result.returncode == 0 and result.stdout.strip() == identity:
            return identity
    raise ArtifactCheckError("Use a full object ID for an available Git commit.")


def head_commit(repo: Path) -> str | None:
    """Capture local HEAD separately from the reviewed commit."""
    result = run_source_git(repo, ["--no-replace-objects", "rev-parse", "--verify", "-q", "HEAD"])
    if result.returncode == 1:
        return None
    if result.returncode != 0:
        raise ArtifactCheckError("Unable to identify local HEAD.")
    return pinned_commit(repo, cast(str, result.stdout).strip())


def tree_kind(repo: Path, revision: str | None, path: str) -> str:
    """Read the mode of an exact entry in a frozen tree."""
    if revision is None:
        return "missing"
    rows = git(
        repo, "--literal-pathspecs", "ls-tree", "-z", "-t", "--full-tree", revision, "--", path
    )
    for row in rows.split(b"\0"):
        fields, _, name = row.partition(b"\t")
        if name == path.encode():
            return TREE_MODES.get(fields.split()[0], "incompatible entry")
    return "missing"


def literal_display(value: str) -> str:
    """Render supplied evidence without terminal control characters."""
    return json.dumps(value, ensure_ascii=True)


def changed_paths(raw: bytes) -> dict[str, str]:
    """Read Git's NUL-delimited name-status report, including both ends of renames."""
    fields = iter(raw.decode("utf-8", errors="surrogateescape").split("\0"))
    changes: dict[str, str] = {}
    labels = {
        "A": "added",
        "D": "deleted",
        "M": "modified",
        "T": "entry type changed",
        "U": "unmerged",
    }
    for status in fields:
        if not status:
            break
        path = next(fields, "")
        if not path:
            raise ArtifactCheckError("Incomplete Git change evidence.")
        if status.startswith("R"):
            target = next(fields, "")
            if not target:
                raise ArtifactCheckError("Incomplete Git rename evidence.")
            changes[path] = f"renamed to {literal_display(target)}"
            changes[target] = f"renamed from {literal_display(path)}"
        else:
            changes[path] = labels.get(status[0], "changed")
    return changes


def staged_changes(repo: Path, head: str | None, version: GitVersion | None) -> dict[str, str]:
    """Describe actual staged changes with intent-to-add entries excluded."""
    prefix, reason = source_fsmonitor_safety(repo, version)
    if reason is not None:
        raise ArtifactCheckError(
            "Unable to inspect the index safely with the available Git configuration."
        )
    head_args = [head] if head is not None else []
    return changed_paths(
        git(
            repo,
            *prefix,
            "diff",
            "--cached",
            "--ita-invisible-in-index",
            "--name-status",
            "--find-renames",
            "--no-ext-diff",
            "--no-textconv",
            "-z",
            *head_args,
            "--",
        )
    )


@dataclass(frozen=True)
class IndexObservation:
    """A staged-change description and whether the index still tracks the path."""

    label: str
    contains_path: bool


def records_removal(change: str) -> bool:
    """Return whether Git reports deletion or a rename away from this path."""
    return change == "deleted" or change.startswith("renamed to ")


def index_observation(
    repo: Path, path: str, reviewed: str, head: str | None, head_kind: str, changes: dict[str, str]
) -> IndexObservation:
    """Distinguish exact deletions from surviving or newly staged descendants."""
    exact = changes.get(path)
    descendants = [change for name, change in changes.items() if name.startswith(f"{path}/")]
    if exact is not None and not records_removal(exact):
        label = "staged-only addition" if exact == "added" and reviewed == "missing" else exact
        return IndexObservation(label, True)
    if any(not records_removal(change) for change in descendants):
        if exact is not None:
            return IndexObservation(f"{exact}, replacement directory staged", True)
        label = (
            "staged-only directory"
            if reviewed == head_kind == "missing"
            else "descendant changes staged"
        )
        return IndexObservation(label, True)
    if exact is not None:
        return IndexObservation(exact, False)
    if not descendants:
        return IndexObservation("unchanged", head_kind != "missing")
    if head is not None and head_kind == "directory":
        names = (
            git(
                repo,
                "--literal-pathspecs",
                "ls-tree",
                "-r",
                "--name-only",
                "-z",
                "--full-tree",
                head,
                "--",
                path,
            )
            .decode("utf-8", errors="surrogateescape")
            .split("\0")
        )
        still_tracked = any(name and name not in changes for name in names)
    else:
        still_tracked = False
    return IndexObservation("descendant removals staged", still_tracked)


def worktree_label(repo: Path, path: str, index: IndexObservation) -> str:
    """Distinguish ignored or untracked copies from entries still in the index."""
    local = local_kind(repo, path)
    if local == "missing":
        return "deleted from working tree or not checked out" if index.contains_path else local
    if index.contains_path:
        return local
    result = run_source_git(repo, ["check-ignore", "--no-index", "-q", "--", f"./{path}"])
    if result.returncode == 0:
        return f"ignored {local}"
    if result.returncode == 1:
        return f"untracked {local}"
    return f"{local}, ignore status unavailable"


def outcome(expectation: Expectation, reviewed: str) -> tuple[bool, str, str]:
    """Determine whether one independent expectation is satisfied."""
    if expectation.disposition is not None:
        return True, expectation.disposition.action, "Retain the owner disposition in the handoff."
    if expectation.kind == "optional":
        return True, "optional", "Keep this output optional unless it is required or claimed."
    if expectation.kind == "absent":
        return (
            (True, "explicitly absent", "Retain the recorded absence.")
            if reviewed == "missing"
            else (
                False,
                "unexpected presence",
                "Reconcile the explicit absence with the reviewed tree.",
            )
        )
    if reviewed == expectation.entry:
        return True, "present", "Record the committed-path check separately from validation."
    action = f"Deliver the expected {expectation.entry} at this path in a newly reviewed commit."
    if expectation.kind == "claimed":
        action += " A verified owner withdrawal or deferral clears only this claim."
    return False, "open", action


def report(
    repo: Path,
    reviewed: str,
    comparison: str | None,
    expectations: list[Expectation],
    stream: TextIO,
    version: GitVersion | None,
) -> int:
    """Report committed evidence and separate local observations for each source."""
    head = head_commit(repo)
    staged = staged_changes(repo, head, version)
    committed: dict[str, str] = {}
    if comparison is not None:
        committed = changed_paths(
            git(
                repo,
                "diff-tree",
                "--no-commit-id",
                "-r",
                "-z",
                "--name-status",
                "--find-renames",
                "--no-ext-diff",
                "--no-textconv",
                comparison,
                reviewed,
            )
        )
    print(f"Reviewed commit {reviewed}", file=stream)
    print(f"Local HEAD {head or 'unborn'}", file=stream)
    print(f"Committed change comparison {comparison or 'unavailable'}", file=stream)
    all_satisfied = True
    for row in expectations:
        reviewed_kind = tree_kind(repo, reviewed, row.path)
        head_kind = reviewed_kind if head == reviewed else tree_kind(repo, head, row.path)
        index = index_observation(repo, row.path, reviewed_kind, head, head_kind, staged)
        ok, status, action = outcome(row, reviewed_kind)
        all_satisfied = all_satisfied and ok
        print(f"{row.identity} [{status}] {literal_display(row.path)}", file=stream)
        print(
            f"  Source {literal_display(row.source)} ({row.kind}, expected {row.entry})",
            file=stream,
        )
        print(f"  Reviewed tree {reviewed_kind}", file=stream)
        if row.path in committed:
            print(f"  Committed change {committed[row.path]}", file=stream)
        print(
            f"  Local evidence HEAD {head_kind}; index {index.label}; "
            f"working tree {worktree_label(repo, row.path, index)}",
            file=stream,
        )
        if row.disposition is not None:
            owner = literal_display(row.disposition.owner)
            evidence = literal_display(row.disposition.evidence)
            print(f"  Recorded owner {owner}, evidence {evidence}", file=stream)
        print(f"  Action {action}", file=stream)
    if all_satisfied:
        print("Committed-path expectations satisfied for this inventory.", file=stream)
    else:
        print("Committed-path expectations remain open. Withhold clean finalization.", file=stream)
    return 0 if all_satisfied else 1


def main(argv: Sequence[str] | None = None) -> int:
    """Run the post-commit check without staging, committing, or running other checks."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--repo-root", type=Path, default=Path.cwd(), help="Downstream Git worktree root."
    )
    parser.add_argument(
        "--reviewed-commit", required=True, help="Full ID of the exact reviewed commit."
    )
    parser.add_argument(
        "--comparison-commit",
        help="Full ID for deletion and rename evidence. Defaults to the reviewed commit's first parent.",
    )
    parser.add_argument(
        "--expectations",
        required=True,
        help="Repository-relative JSON inventory path, or - to read standard input.",
    )
    args = parser.parse_args(argv)
    try:
        repo = args.repo_root.resolve()
        top_level = Path(git(repo, "rev-parse", "--show-toplevel").decode().strip()).resolve()
        if top_level != repo:
            raise ArtifactCheckError("Select the downstream Git worktree root.")
        version = detect_git_version()
        if partial_promisor_guard_reason(repo, version) is not None:
            raise ArtifactCheckError(
                "Unable to guarantee read-only object lookup. Use Git 2.45 or later or a complete local clone."
            )
        reviewed = pinned_commit(repo, args.reviewed_commit)
        comparison: str | None
        if args.comparison_commit is not None:
            comparison = pinned_commit(repo, args.comparison_commit)
        else:
            parents = git(repo, "rev-list", "--parents", "-n", "1", reviewed).decode().split()
            comparison = parents[1] if len(parents) > 1 else None
        if args.expectations == "-":
            source = sys.stdin.buffer.read().decode("utf-8-sig")
        else:
            plan = exact_path(args.expectations)
            if local_kind(repo, plan) != "file":
                raise ArtifactCheckError(
                    "The expectation inventory must be a regular file inside the worktree."
                )
            source = (repo / plan).read_text(encoding="utf-8-sig")
        return report(repo, reviewed, comparison, parse_expectations(source), sys.stdout, version)
    except (ArtifactCheckError, MaterializationError, UnicodeError, OSError) as error:
        detail = (
            str(error)
            if isinstance(error, ArtifactCheckError)
            else "Unable to read adoption artifact evidence."
        )
        print(detail, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
