"""Persist the local template source-review task in operator-owned adoption state."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

STATE_FILENAME = "source-review-state.json"
STATE_OWNER = "template-sync-source-review"
MAX_STATE_BYTES = 1024 * 1024
FULL_COMMIT = re.compile(r"[0-9a-f]{40}")
REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)

# The running installation can be updated during materialization. Freeze its
# reviewed reader during import and send those bytes to the isolated child.
# The child runs this module through stdin and does not reopen the helper.
_FRESH_READER_SOURCE = Path(__file__).read_bytes() if __name__ != "__main__" else None


class SourceReviewStateError(ValueError):
    """The selected source-review state cannot be read or updated safely."""


@dataclass(frozen=True)
class ReviewObservation:
    """The source evidence and reviewed assertion from a local materialization invocation."""

    source_root: Path
    adopter_root: Path
    source_lineage: str
    reviewed_sha: str | None
    assertion_source: str | None
    observed_head: str | None
    unstamped_reason: str | None
    cross_check_note: str | None


@dataclass(frozen=True)
class StateLocation:
    """A canonical state directory with a stable filesystem identity."""

    directory: Path
    identity: tuple[int, int]

    @property
    def path(self) -> Path:
        return self.directory / STATE_FILENAME

    def check(self) -> None:
        """Refuse subsequent operations if the selected directory has changed."""
        if directory_identity(self.directory) != self.identity:
            raise SourceReviewStateError("The selected state directory changed.")


def reparse_or_link(info: os.stat_result) -> bool:
    """Recognize links and Windows reparse points before performing file I/O."""
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & REPARSE_POINT
    )


def directory_identity(path: Path) -> tuple[int, int]:
    """Recognize an ordinary, existing, canonical directory."""
    if path.resolve(strict=True) != path:
        raise SourceReviewStateError("Select a canonical state directory without links.")
    for parent in (path, *path.parents):
        if reparse_or_link(parent.lstat()):
            raise SourceReviewStateError("The selected state directory traverses a link.")
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or not info.st_ino:
        raise SourceReviewStateError("Select an existing state directory with a stable identity.")
    return info.st_dev, info.st_ino


def select_location(directory: Path) -> StateLocation:
    """Bind the caller's explicitly selected operator-owned directory."""
    try:
        absolute = Path(os.path.abspath(directory.expanduser()))
    except RuntimeError as error:
        raise SourceReviewStateError("The selected state directory cannot be expanded.") from error
    return StateLocation(absolute, directory_identity(absolute))


@dataclass(frozen=True)
class StateSnapshot:
    """Byte and file identity used for readback and concurrent-write detection."""

    raw: bytes | None
    signature: tuple[int, int, int, int] | None
    document: dict[str, Any]


@dataclass(frozen=True)
class JsonNumber:
    """Keep a decoder-validated number token without rounding owner data."""

    token: str


def encode_state_value(value: Any, depth: int = 0) -> str:
    """Encode the owned state and keep numeric tokens from retained JSON exact."""
    if isinstance(value, JsonNumber):
        return value.token
    if isinstance(value, dict) and value:
        start, end = "{", "}"
        entries = (
            f"{json.dumps(key)}: {encode_state_value(item, depth + 1)}"
            for key, item in value.items()
        )
    elif isinstance(value, list) and value:
        start, end = "[", "]"
        entries = (encode_state_value(item, depth + 1) for item in value)
    else:
        return json.dumps(value, ensure_ascii=True, allow_nan=False)
    indentation = "\n" + "  " * depth
    child_indentation = indentation + "  "
    return start + child_indentation + ("," + child_indentation).join(entries) + indentation + end


def unique_mapping(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject ambiguity from repeated keys at every level of the state file."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise SourceReviewStateError("The state document has a repeated key.")
        result[key] = value
    return result


def reject_json_constant(_: str) -> None:
    raise SourceReviewStateError("The state document contains a non-JSON number.")


def file_signature(info: os.stat_result) -> tuple[int, int, int, int]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def read_state(location: StateLocation) -> StateSnapshot:
    """Read a bounded regular state file and validate its ownership envelope."""
    location.check()
    path = location.path
    try:
        before = path.lstat()
    except FileNotFoundError:
        return StateSnapshot(None, None, {"schema_version": 1, "owner": STATE_OWNER, "tasks": {}})
    if reparse_or_link(before) or not stat.S_ISREG(before.st_mode) or not before.st_ino:
        raise SourceReviewStateError("The source-review state must be an ordinary file.")
    signature = file_signature(before)
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        if file_signature(os.fstat(stream.fileno())) != signature:
            raise SourceReviewStateError("The state file changed before it was opened.")
        raw = stream.read(MAX_STATE_BYTES + 1)
        if file_signature(os.fstat(stream.fileno())) != signature:
            raise SourceReviewStateError("The state file changed during the read.")
    location.check()
    if file_signature(path.lstat()) != signature:
        raise SourceReviewStateError("The state file changed during the read.")
    if len(raw) > MAX_STATE_BYTES:
        raise SourceReviewStateError("The source-review state exceeds its size limit.")
    try:
        document = json.loads(
            raw,
            object_pairs_hook=unique_mapping,
            parse_int=JsonNumber,
            parse_float=JsonNumber,
            parse_constant=reject_json_constant,
        )
    except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise SourceReviewStateError("The source-review state is not valid JSON.") from error
    if (
        not isinstance(document, dict)
        or document.get("schema_version") != JsonNumber("1")
        or document.get("owner") != STATE_OWNER
        or not isinstance(document.get("tasks"), dict)
        or any(not isinstance(task, dict) for task in document["tasks"].values())
    ):
        raise SourceReviewStateError(
            "The selected file is not a tool-owned source-review state file."
        )
    return StateSnapshot(raw, signature, document)


def identity_digest(*parts: str) -> str:
    """Bind path and lineage identities without storing local absolute paths."""
    encoded = json.dumps(parts, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


def root_key(root: Path) -> str:
    return os.path.normcase(str(root))


def task_identity(observed: ReviewObservation, location: StateLocation) -> dict[str, str]:
    """Match the requested source, adopter and exact retained task destination."""
    return {
        "source": identity_digest(root_key(observed.source_root), observed.source_lineage),
        "adopter": identity_digest(root_key(observed.adopter_root)),
        "destination": identity_digest(root_key(location.path)),
    }


def is_pending_review_task(task: dict[str, Any]) -> bool:
    """Recognize a retained unchecked task with an unset reviewed commit."""
    return task.get("status") == "pending" and task.get("reviewed_sha") is None


def resolved_reviewed_sha(task: dict[str, Any]) -> str | None:
    """Recognize complete retained resolution evidence."""
    sha = task.get("reviewed_sha")
    if (
        task.get("status") == "resolved"
        and isinstance(sha, str)
        and FULL_COMMIT.fullmatch(sha)
        and task.get("assertion_source")
        in ("explicit reviewed commit", "--stamp-resolved-source-as-reviewed")
    ):
        return sha
    return None


def propose_state(
    prior: StateSnapshot, identity: dict[str, str], observed: ReviewObservation
) -> tuple[str, dict[str, Any] | None]:
    """Create the unchecked task or resolve the one matching pending record."""
    task_id = identity_digest(identity["source"], identity["adopter"], identity["destination"])
    tasks = prior.document["tasks"]
    matching = [
        key
        for key, record in tasks.items()
        if all(record.get(field) == value for field, value in identity.items())
    ]
    previous = tasks.get(task_id)
    if matching not in ([], [task_id]) or (
        previous is not None
        and (matching != [task_id] or previous.get("status") not in ("pending", "resolved"))
    ):
        raise SourceReviewStateError("The selected source-review task is ambiguous or mismatched.")
    if previous is not None and previous.get("status") == "resolved":
        if resolved_reviewed_sha(previous) is None:
            raise SourceReviewStateError("The prior source-review resolution is unverified.")
        return task_id, None
    if previous is not None and not is_pending_review_task(previous):
        raise SourceReviewStateError("The prior source-review task is unverified.")
    if observed.reviewed_sha is not None and previous is None:
        return task_id, None
    task = {
        **(previous or {}),
        **identity,
        "status": "pending" if observed.reviewed_sha is None else "resolved",
        "reviewed_sha": observed.reviewed_sha,
        "assertion_source": observed.assertion_source,
        "observed_head": observed.observed_head,
        "unstamped_reason": observed.unstamped_reason,
        "cross_check_note": observed.cross_check_note,
    }
    return task_id, {**prior.document, "tasks": {**tasks, task_id: task}}


@dataclass(frozen=True)
class StateWriteResult:
    """The actual publication and fresh-read outcome for the proposed record."""

    status: str
    attempted: bool
    recovery_snapshot: str | None = None


def verify_fresh_state(location: StateLocation, expected: bytes) -> bool:
    """Compare exact validated bytes using a fresh read-only Python process."""
    if _FRESH_READER_SOURCE is None:
        raise SourceReviewStateError("The reviewed state reader is unavailable.")
    location.check()
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-", str(location.directory)],
        input=_FRESH_READER_SOURCE,
        capture_output=True,
        check=False,
        timeout=30,
    )
    location.check()
    return result.returncode == 0 and result.stdout.strip() == hashlib.sha256(
        expected
    ).hexdigest().encode("ascii")


def stage_state_bytes(directory: Path, prefix: str, content: bytes) -> Path:
    """Stage a durable, privately named file alongside the state destination."""
    with tempfile.NamedTemporaryFile(
        mode="wb", dir=directory, prefix=prefix, delete=False
    ) as stream:
        path = Path(stream.name)
        try:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        except OSError:
            stream.close()
            path.unlink(missing_ok=True)
            raise
    return path


def publish_state(
    location: StateLocation, prior: StateSnapshot, document: dict[str, Any]
) -> StateWriteResult:
    """Publish under a cooperative lock in the explicitly trusted parent."""
    try:
        expected = (encode_state_value(document) + "\n").encode("utf-8")
    except ValueError, RecursionError:
        return StateWriteResult("incomplete; proposed state cannot be safely serialized", False)
    if len(expected) > MAX_STATE_BYTES:
        return StateWriteResult("incomplete; proposed state exceeds its size limit", False)
    if prior.raw is not None and document == prior.document:
        try:
            if verify_fresh_state(location, prior.raw):
                return StateWriteResult("verified on fresh read; state already matched", False)
        except OSError, SourceReviewStateError, subprocess.SubprocessError:
            pass
        return StateWriteResult("unverified; fresh read did not confirm the prior state", False)

    lock_path = location.directory / f".{STATE_FILENAME}.lock"
    temporary: Path | None = None
    recovery: Path | None = None
    lock_signature: tuple[int, int] | None = None
    publication_uncertain = False
    try:
        location.check()
        try:
            lock = lock_path.open("xb")
        except FileExistsError:
            return StateWriteResult(f"incomplete; lock {lock_path.name} already exists", False)
        with lock:
            info = os.fstat(lock.fileno())
            lock_signature = info.st_dev, info.st_ino
        if read_state(location) != prior:
            return StateWriteResult("incomplete; another writer changed the selected state", False)
        temporary = stage_state_bytes(location.directory, f".{STATE_FILENAME}.", expected)
        if prior.raw is not None:
            recovery = stage_state_bytes(location.directory, ".source-review-prior-", prior.raw)
        if read_state(location) != prior:
            return StateWriteResult("incomplete; another writer changed the selected state", True)
        publication_uncertain = True
        if prior.raw is None:
            os.link(temporary, location.path)
        else:
            os.replace(temporary, location.path)
        if verify_fresh_state(location, expected):
            publication_uncertain = False
            return StateWriteResult("verified on fresh read", True)
        return StateWriteResult(
            "unverified; fresh read did not match the proposed task",
            True,
            recovery.name if recovery else None,
        )
    except OSError, SourceReviewStateError, subprocess.SubprocessError:
        if publication_uncertain:
            try:
                if read_state(location) == prior:
                    publication_uncertain = False
                    return StateWriteResult("incomplete; prior state confirmed unchanged", True)
            except OSError, SourceReviewStateError:
                pass
            return StateWriteResult(
                "unverified; publication outcome is unknown",
                True,
                recovery.name if recovery else None,
            )
        return StateWriteResult(
            "incomplete; a safe publication could not proceed", lock_signature is not None
        )
    finally:
        try:
            location.check()
            if temporary is not None:
                temporary.unlink(missing_ok=True)
            if recovery is not None and not publication_uncertain:
                recovery.unlink(missing_ok=True)
            if lock_signature is not None:
                info = lock_path.lstat()
                if (info.st_dev, info.st_ino) == lock_signature and not reparse_or_link(info):
                    lock_path.unlink()
        except OSError, SourceReviewStateError:
            # A stale lock blocks later writes until the operator inspects the directory.
            pass


def format_source_diagnostic(detail: str) -> str:
    """Keep source diagnostics printable and on a single line."""
    return detail if detail.isprintable() else repr(detail)


def report_source_review(
    observed: ReviewObservation,
    directory: Path | None,
    *,
    write: bool,
    completed: bool,
) -> tuple[str, ...]:
    """Report pending work or resolve an authorized task after materialization completes."""
    if observed.reviewed_sha is not None and directory is None and not write:
        return ()
    pending = observed.reviewed_sha is None
    if not pending and not completed:
        return (
            "Source-review task retirement blocked:",
            "  Durable task update incomplete; materialization did not complete. No write attempted.",
        )
    lines = [
        (
            "[ ] Review the selected local template source and record the reviewed commit."
            if pending
            else "Source-review task update for the accepted assertion."
        )
    ]
    lines.append(f"  Reviewed commit: {observed.reviewed_sha or 'unset'}")
    if observed.assertion_source is not None:
        lines.append(f"  Assertion source: {observed.assertion_source}")
    if observed.observed_head is not None:
        lines.append(
            f"  Observed candidate HEAD: {format_source_diagnostic(observed.observed_head)}"
        )
    if observed.unstamped_reason is not None:
        lines.append(
            f"  Source cannot be stamped: {format_source_diagnostic(observed.unstamped_reason)}"
        )
    if directory is None:
        status = (
            "incomplete; no state directory selected"
            if write
            else "preview; no state directory selected"
        )
        lines.append(f"  Durable task update {status}. No write attempted.")
        return tuple(lines)
    try:
        location = select_location(directory)
        if any(
            location.directory.is_relative_to(root)
            for root in (observed.source_root, observed.adopter_root)
        ):
            raise SourceReviewStateError(
                "Select a state directory outside the source and adopter checkouts."
            )
        prior = read_state(location)
        task_id, proposed = propose_state(prior, task_identity(observed, location), observed)
    except SourceReviewStateError as error:
        lines.append(f"  Durable task update incomplete. {error} No write attempted.")
        return tuple(lines)
    except OSError:
        lines.append(
            "  Durable task update incomplete; state path unavailable. No write attempted."
        )
        return tuple(lines)
    lines.append(f"  Source-review task: {task_id}")
    previous = prior.document["tasks"].get(task_id)
    if proposed is None:
        retained_sha = resolved_reviewed_sha(previous) if previous is not None else None
        if retained_sha is not None:
            lines.append(
                f"  Prior retained task remains resolved for {retained_sha}. No write attempted."
            )
        else:
            lines.append("  No matching pending task was updated. No write attempted.")
        return tuple(lines)
    if previous is not None:
        lines.append(f"  Prior retained task status: {previous.get('status', 'unknown')}")
    if not write:
        lines.append(
            "  Durable task update incomplete; read-only preview. No write requested or attempted."
        )
        return tuple(lines)
    result = publish_state(location, prior, proposed)
    action = "Write attempted." if result.attempted else "No write attempted."
    lines.append(f"  Durable task update {result.status}. {action}")
    if result.recovery_snapshot is not None:
        lines.append(
            f"  Prior state retained in {result.recovery_snapshot} in the selected directory."
        )
    if not pending and result.status.startswith("verified"):
        lines[0] = "[x] Review the selected local template source and record the reviewed commit."
    return tuple(lines)


def read_adopter_tasks(directory: Path, adopter: Path) -> tuple[str, ...]:
    """Read a retained adopter's tasks without refreshing the checklist or any state."""
    try:
        location = select_location(directory)
        snapshot = read_state(location)
    except OSError, SourceReviewStateError:
        return ("Source-review state unavailable or unverified.",)
    adopter_id = identity_digest(root_key(adopter))
    destination_id = identity_digest(root_key(location.path))
    lines = []
    for task_id, task in snapshot.document["tasks"].items():
        if task.get("adopter") != adopter_id or task.get("destination") != destination_id:
            continue
        source_id = task.get("source")
        if not isinstance(source_id, str) or task_id != identity_digest(
            source_id, adopter_id, destination_id
        ):
            return ("Source-review state unavailable or unverified.",)
        resolved = resolved_reviewed_sha(task) is not None
        if not resolved and not is_pending_review_task(task):
            return ("Source-review state unavailable or unverified.",)
        box = "[x]" if resolved else "[ ]"
        lines.append(
            f"{box} Review the selected local template source and record the reviewed commit."
        )
        lines.append(f"  Source-review task: {task_id!r}")
        for name, label in (
            ("reviewed_sha", "Reviewed commit"),
            ("observed_head", "Observed candidate HEAD"),
            ("unstamped_reason", "Source cannot be stamped"),
            ("assertion_source", "Assertion source"),
            ("cross_check_note", "Cross-check"),
        ):
            value = task.get(name)
            if isinstance(value, str):
                lines.append(f"  {label}: {value!r}")
            elif name == "reviewed_sha" and not resolved:
                lines.append("  Reviewed commit: unset")
    return tuple(lines) or ("No retained source-review task matches this adopter and destination.",)


def main() -> int:
    """Return the digest after an independent, read-only, validated state read."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("state_directory", type=Path)
    args = parser.parse_args()
    try:
        snapshot = read_state(select_location(args.state_directory))
    except OSError, SourceReviewStateError:
        return 1
    if snapshot.raw is None:
        return 1
    print(hashlib.sha256(snapshot.raw).hexdigest())
    return 0


if __name__ == "__main__":
    sys.exit(main())
